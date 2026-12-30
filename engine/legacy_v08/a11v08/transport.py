import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


def redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, '[REDACTED]') if secret else value
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: redact(item, secret) for key, item in value.items()}
    return value


class ModelError(Exception):
    def __init__(self, category, retry_after=None):
        super().__init__(category)
        self.category = category
        self.retry_after = retry_after


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _call(profile, prompt, timeout):
    """One request to the frozen official endpoint, with no transport retries."""
    if profile['base_url'] != 'https://api.deepseek.com/v1' or profile['max_retries'] != 0:
        raise ValueError('Expected the official DeepSeek endpoint with retries disabled')
    secret = os.environ.get(profile['api_key_env'])
    if not secret:
        raise ValueError('Missing model API environment variable')
    body = {'model': profile['model'], 'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': profile['generation']['max_output_tokens'], 'stream': False,
            **profile['provider_options']['extra_body']}
    request = Request(profile['base_url'] + '/chat/completions', json.dumps(body).encode(),
                      {'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json'})
    opener = build_opener(ProxyHandler({}), NoRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = json.load(response)
    except HTTPError as error:
        delay = error.headers.get('Retry-After') if error.headers else None
        raise ModelError({401: 'unauthorized', 402: 'insufficient_balance', 403: 'forbidden', 429: 'rate_limited'}
                         .get(error.code, 'unknown_transport' if error.code>=500 else 'http_error'), int(delay) if delay and delay.isdecimal() else None) from None
    except OSError:
        raise ModelError('unknown_transport') from None
    if not isinstance(raw,dict):raise ModelError("unknown_transport")
    if raw.get("error") is not None:
        err=raw["error"];code=err.get("code") if isinstance(err,dict) else None
        if isinstance(code,str) and code.isdecimal():code=int(code)
        raise ModelError({401:"unauthorized",402:"insufficient_balance",403:"forbidden",429:"rate_limited"}.get(code,"http_error" if type(code) is int and 400<=code<500 else "unknown_transport"))
    try:
        choice=raw["choices"][0];content=choice["message"].get("content");finish=choice["finish_reason"]
        if content is not None and not isinstance(content,str):raise TypeError()
        if finish is not None and not isinstance(finish,str):raise TypeError()
    except (KeyError,IndexError,TypeError,AttributeError):raise ModelError("unknown_transport") from None
    return {'content': content or '', 'finish_reason': finish,
            'requested_model': profile['model'], 'returned_model': raw.get('model'),
            'service_fingerprint': raw.get('system_fingerprint'), 'usage': raw.get('usage'),
            'response_id': raw.get('id')}


def official(profile, prompt, timeout, attempt):
    name = profile['api_key_env']
    if not os.environ.get(name):
        raise ValueError('Missing model API environment variable')
    env = {name: os.environ[name], 'PYTHONUTF8': '1'}
    if os.name == 'nt' and 'SystemRoot' in os.environ:
        env['SystemRoot'] = os.environ['SystemRoot']
    try:
        result = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).absolute())],
                                input=json.dumps([profile, prompt, timeout]).encode(),
                                capture_output=True, timeout=timeout, env=env, check=False)
        if result.returncode:
            raise ModelError('unknown_transport')
        response = json.loads(result.stdout)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        raise ModelError('unknown_transport') from None
    if 'error' in response:
        raise ModelError(response['error'], response.get('retry_after'))
    return response


if __name__ == '__main__':
    profile, prompt, timeout = json.load(sys.stdin)
    try:
        result = _call(profile, prompt, timeout)
    except ModelError as error:
        result = {'error': error.category, 'retry_after': error.retry_after}
    print(json.dumps(redact(result, os.environ.get(profile['api_key_env']))))
