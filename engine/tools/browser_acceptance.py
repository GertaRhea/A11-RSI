"""Exercise rendered offline pages in a local Firefox WebDriver session."""
import base64
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from a11v09.archive import export
from a11v09.cli import demo
from a11v09.core import save
from a11v09.harness import create_template
from a11v09.runtime import Controller


COLLECT_ERRORS = """
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<script>
window.a11Errors = [];
window.addEventListener('error', event => a11Errors.push(event.message || 'Resource error'), true);
window.addEventListener('unhandledrejection', event => a11Errors.push(String(event.reason)));
window.addEventListener('securitypolicyviolation', event => a11Errors.push(event.violatedDirective));
const originalConsoleError = console.error;
console.error = (...args) => { a11Errors.push(args.map(String).join(' ')); originalConsoleError(...args); };
</script>
"""

INTERACTION = """
const $ = id => document.getElementById(id);
const require = (condition, message) => { if (!condition) throw new Error(message); };
const page = JSON.parse($('data').textContent);
const checks = {};
function click(version) {
    document.querySelector('[data-version="' + version + '"]').click();
    require($('title').textContent === version, 'Version did not update');
}
function choose(select, version, task, ratio) {
    const record = page.nodes.find(node => node.version_id === version).evaluations.find(e =>
        e.task === task && e.ratio === ratio && e.tier === 'L1');
    require(record, 'Expected evaluation missing');
    $(select).value = record.evaluation_id;
    $(select).dispatchEvent(new Event('change'));
    return record.evaluation_id;
}
click('V000');
require($('state').textContent.includes('ACTIVE'), 'Rollback active state missing');
click('V001');
require($('diff').textContent.includes('Generate a robust candidate'), 'Prompt diff missing');
require($('other').value === 'V000', 'Parent comparison not selected');
click('V002');
require($('diff').textContent.includes('summary.py'), 'Extension diff missing');
require($('details').textContent.includes('simulated_applied'), 'Tool evidence missing');
checks.three_nodes_and_diff = 'pass';

const spooky = 'spooky-author-identification';
const leaf = 'leaf-classification';
const left = choose('eval', 'V002', spooky, 0.1);
const right = choose('otherEval', 'V000', spooky, 0.1);
$('compare').click();
let result = JSON.parse($('cmp').textContent);
require(result.comparable && result.left === left && result.right === right, 'Same-level comparison mismatch');
choose('otherEval', 'V000', spooky, 0.3);
$('compare').click();
require($('cmp').textContent.includes('不可比'), 'Different-level comparison not rejected');
choose('eval', 'V002', leaf, 0.5);
$('compare').click();
require($('cmp').textContent.includes('不可比') && $('scores').textContent.includes(leaf),
        'Task switch or incomparable result missing');
checks.task_and_level_comparison = 'pass';
return {checks, errors: a11Errors, resources: performance.getEntriesByType('resource').map(item => item.name)};
"""

INERT = '</script><strong id="a11-untrusted-marker">ordinary fixture text</strong> api_key: fictitious-browser-marker-7341'
TEXT_CHECK = """
const text = document.getElementById('details').textContent;
if (document.getElementById('a11-untrusted-marker') || !text.includes('ordinary fixture text')) {
    throw new Error('User notes were not rendered as plain text');
}
if (text.includes('fictitious-browser-marker-7341') || !text.includes('[REDACTED]')) {
    throw new Error('Synthetic credential was retained in rendered metadata');
}
if (!document.getElementById('cmp') || !document.querySelector('[data-version="V000"]')) {
    throw new Error('Pending version interface missing');
}
document.getElementById('compare').click();
return {checks: {untrusted_notes_as_text: 'pass', masked_browser_metadata: 'pass', pending_version: 'pass'},
        errors: a11Errors, resources: performance.getEntriesByType('resource').map(item => item.name)};
"""


def instrument(page, destination):
    html = page.read_text(encoding="utf-8")
    head, separator, rest = html.partition("<title>")
    if not separator:
        raise ValueError("Missing HTML header")
    destination.write_text(head + COLLECT_ERRORS + separator + rest, encoding="utf-8")


@contextmanager
def browser(destination):
    driver = shutil.which("geckodriver") or "/snap/bin/geckodriver"
    if not Path(driver).is_file():
        raise RuntimeError("Firefox geckodriver is not installed")
    opener = build_opener(ProxyHandler({}))
    with socket.socket() as provisional:
        provisional.bind(("127.0.0.1", 0))
        port = provisional.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    def call(method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = Request(base + path, data=body, method=method, headers={"Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=35) as result:
                return json.load(result)["value"]
        except HTTPError as error:
            with error:
                body = error.read(4096).decode("utf-8", errors="replace")
            raise RuntimeError(f"Firefox WebDriver {method} {path}: {body}") from error
    with (destination / "geckodriver.log").open("wb") as log:
        driver_process = subprocess.Popen([driver, "--host", "127.0.0.1", "--port", str(port)],
                                          stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        session = None
        try:
            for _ in range(40):
                if driver_process.poll() is not None:
                    raise RuntimeError("geckodriver exited; see geckodriver.log")
                try:
                    call("GET", "/status")
                    break
                except URLError:
                    time.sleep(.1)
            else:
                raise RuntimeError("geckodriver did not start")
            session = call("POST", "/session", {"capabilities":{"alwaysMatch":{
                "browserName":"firefox", "moz:firefoxOptions":{
                    "args":["-headless", "-offline"],
                    "prefs":{
                        "network.proxy.type": 1,
                        "network.proxy.http": "127.0.0.1", "network.proxy.http_port": 9,
                        "network.proxy.ssl": "127.0.0.1", "network.proxy.ssl_port": 9,
                        "network.proxy.socks": "127.0.0.1", "network.proxy.socks_port": 9,
                        "network.proxy.no_proxies_on": "", "network.prefetch-next": False,
                        "network.dns.disablePrefetch": True,
                        "network.captive-portal-service.enabled": False,
                        "network.connectivity-service.enabled": False,
                    }
                }
            }}})
            route = "/session/" + session["sessionId"]
            yield lambda method, path, data=None: call(method, route + path, data)
        finally:
            if session:
                try:
                    call("DELETE", "/session/" + session["sessionId"])
                except (URLError, RuntimeError, TimeoutError):
                    pass
            if driver_process.poll() is None:
                driver_process.terminate()
                try:
                    driver_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    driver_process.kill()
                    driver_process.wait()


def accept(destination):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    work = destination / "demo"
    Controller.init(work)
    demo(work)
    pending = destination / "pending"
    controller = Controller.init(pending)
    create_template(destination / "template")
    controller.vm.create(destination / "template", notes=INERT)
    export(pending)

    interactive = destination / "version_tree_test.html"
    inactive = destination / "pending_tree_test.html"
    instrument(work / "evolution_tree.html", interactive)
    instrument(pending / "evolution_tree.html", inactive)
    evidence = {"status":"blocked", "checks": {}, "page_runtime_errors":[], "page_resources":[]}
    try:
        with browser(destination) as call:
            call("POST", "/window/rect", {"width": 1440, "height": 1000})
            for page, script in ((interactive, INTERACTION), (inactive, TEXT_CHECK)):
                call("POST", "/url", {"url": page.as_uri()})
                result = call("POST", "/execute/sync", {"script": script, "args":[]})
                evidence["checks"].update(result["checks"])
                evidence["page_runtime_errors"].extend(result["errors"])
                evidence["page_resources"].extend(result["resources"])
                image = call("GET", "/screenshot")
                (destination/f"{page.stem}.png").write_bytes(base64.b64decode(image))
        if evidence["page_runtime_errors"] or evidence["page_resources"]:
            raise RuntimeError("Page produced a runtime error or attempted to load a resource")
        evidence["status"] = "passed"
    except (RuntimeError, OSError, URLError) as error:
        evidence["reason"] = str(error)
        raise
    finally:
        save(destination/"browser_receipt.json", evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    accept(sys.argv[1])
