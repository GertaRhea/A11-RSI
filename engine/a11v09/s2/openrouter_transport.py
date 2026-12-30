"""One fixed OpenRouter request. No fallback model, redirect, retry or raw reasoning logging."""
import json,os
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler

ENDPOINT="https://openrouter.ai/api/v1/chat/completions"

class TransportError(Exception):
    def __init__(self,category,retry_after=None):
        super().__init__(category);self.category=category;self.retry_after=retry_after

class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):return None

def category(code):
    if type(code) is str and code.isdecimal():code=int(code)
    if type(code) is not int or code>=500:return "unknown_transport"
    return {401:"unauthorized",402:"insufficient_balance",403:"forbidden",429:"rate_limited"}.get(code,"http_error" if 300<=code<500 else "unknown_transport")

def retry_after(headers):
    value=headers.get("Retry-After") if headers else None
    if not value:return None
    if value.isdecimal():return int(value)
    try:return max(0,int((parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds())+1)
    except (ValueError,TypeError,OverflowError):return None


def network_handler():
    from urllib.request import getproxies_environment,proxy_bypass_environment
    from urllib.parse import urlsplit
    mode=os.environ.get("A11_OPENROUTER_NETWORK","direct").strip().lower()
    if mode=="direct":return ProxyHandler({})
    if mode!="system":raise TransportError("invalid_network_mode")
    address=getproxies_environment().get("https","")
    try:
        parsed=urlsplit(address)
        valid=(parsed.scheme=="http" and parsed.hostname and parsed.port and
               parsed.username is None and parsed.password is None and
               parsed.path in ("","/") and not parsed.query and not parsed.fragment)
    except ValueError: valid=False
    if not valid:raise TransportError("expected_https_proxy_http_host_port")
    if proxy_bypass_environment("openrouter.ai"):raise TransportError("openrouter_in_no_proxy")
    return ProxyHandler({"https":address})

def make_opener():
    return build_opener(network_handler(),NoRedirects())

def http_failure(exc):
    if exc.code==403:
        try:
            obj=json.loads(exc.read(16384))
            err=obj["error"]
            if (err.get("metadata",{}).get("failed_routing_step")=="Gate Endpoints with Geo Restrictions"
                    or err.get("message")=="This model is not available in your region."):
                return "forbidden_region"
        except (ValueError,KeyError,TypeError,AttributeError,OSError):pass
    return category(exc.code)

def call_openrouter(cfg,payload,timeout):
    secret=os.environ.get("OPENROUTER_API_KEY")
    if not secret:raise TransportError("missing_credential")
    if timeout<=0:raise TransportError("deadline")
    body={"model":cfg["model"],"messages":[{"role":"user","content":json.dumps(payload,ensure_ascii=False)}],
          "reasoning":{"effort":cfg["effort"]},"max_tokens":cfg["max_output_tokens"],"stream":False,
          "provider":{"max_price":cfg["max_price"],"allow_fallbacks":False,"require_parameters":True}}
    req=Request(ENDPOINT,json.dumps(body,ensure_ascii=False).encode("utf-8"),
                {"Authorization":"Bearer "+secret,"Content-Type":"application/json"},method="POST")
    try:
        with make_opener().open(req,timeout=min(timeout,cfg["timeout"])) as response:
            raw=json.load(response)
            headers=getattr(response,"headers",None)
    except HTTPError as exc:raise TransportError(http_failure(exc),retry_after(exc.headers)) from None
    except (OSError,ValueError,TypeError,UnicodeError):raise TransportError("unknown_transport") from None
    if not isinstance(raw,dict):raise TransportError("unknown_transport")
    if raw.get("error") is not None:
        err=raw["error"];raise TransportError(category(err.get("code") if isinstance(err,dict) else None),retry_after(headers))
    try:
        choice=raw["choices"][0];message=choice["message"];content=message.get("content")
        finish=choice["finish_reason"]
        if finish is not None and not isinstance(finish,str):raise TypeError()
        if content is None:content=""
        if not isinstance(content,str):raise TypeError()
    except (KeyError,IndexError,TypeError,AttributeError):raise TransportError("unknown_transport") from None
    def clean(v):return v.replace(secret,"[REDACTED]") if isinstance(v,str) else None
    return {"content":clean(content),"finish_reason":clean(finish),"requested_model":cfg["model"],
            "returned_model":clean(raw.get("model")),"response_id":clean(raw.get("id")),
            "service_fingerprint":clean(raw.get("system_fingerprint")),"route_provider":clean(raw.get("provider")),
            "usage":raw.get("usage") if isinstance(raw.get("usage"),dict) else None}
