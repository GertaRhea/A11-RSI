"""Lazy LangChain provider loading; no vendor SDK is needed for Ollama-only runs."""
import importlib
import importlib.metadata
import os
import math

from .base import GenerationResult

PROVIDERS = {
    'compatible':('langchain_openai','ChatOpenAI','langchain-openai'),
    'anthropic':('langchain_anthropic','ChatAnthropic','langchain-anthropic'),
    'google_genai':('langchain_google_genai','ChatGoogleGenerativeAI','langchain-google-genai'),
    'deepseek':('langchain_deepseek','ChatDeepSeek','langchain-deepseek'),
    'openrouter':('langchain_openrouter','ChatOpenRouter','langchain-openrouter'),
}


def normalize_message(message):
    raw = message.model_dump(mode='json')
    content = raw.get('content','')
    text, reasoning = [], []
    if isinstance(content, str): text.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str): text.append(block)
            elif isinstance(block, dict):
                if block.get('type') in ['text','output_text']: text.append(block.get('text',''))
                elif block.get('type') in ['thinking','reasoning']:
                    item = block.get('thinking') or block.get('reasoning')
                    if isinstance(item, str): reasoning.append(item)
    metadata, extra = raw.get('response_metadata') or {}, raw.get('additional_kwargs') or {}
    if not reasoning:
        item = extra.get('reasoning_content') or extra.get('reasoning')
        if isinstance(item, str): reasoning.append(item)
    usage = raw.get('usage_metadata') or {}
    provider_usage = metadata.get('token_usage') or metadata.get('usage') or {}
    input_tokens = usage.get('input_tokens',provider_usage.get('prompt_tokens',provider_usage.get('input_tokens')))
    output_tokens = usage.get('output_tokens',provider_usage.get('completion_tokens',provider_usage.get('output_tokens')))
    detail = usage.get('output_token_details') or provider_usage.get('completion_tokens_details') or {}
    reason_tokens = detail.get('reasoning',detail.get('reasoning_tokens'))
    reason = metadata.get('finish_reason') or metadata.get('stop_reason')
    if isinstance(reason, str):
        reason = reason.lower()
        reason = {'max_tokens':'length','max_token':'length','end_turn':'stop','stop_sequence':'stop'}.get(reason, reason)
    return GenerationResult(''.join(text),'\n'.join(reasoning) if reasoning else None,
                            reason,input_tokens,output_tokens,reason_tokens,raw,
                            returned_model=metadata.get('model_name') or metadata.get('model') or metadata.get('model_version'))


class LangChainBackend:
    def __init__(self, args, profile, model_factory=None):
        self.args, self.profile, self.model_factory = args, profile, model_factory
        self.model = None

    def parameters(self):
        settings, a = self.profile.settings, self.args
        provider = settings.get('provider')
        if provider not in PROVIDERS: raise ValueError('Unsupported LangChain provider: '+str(provider))
        pricing = settings.get('pricing')
        if pricing:
            for key in ['input_per_million','output_per_million']:
                rate = pricing[key]
                if not isinstance(rate,(int,float)) or not math.isfinite(rate) or rate < 0:
                    raise ValueError('Configured pricing rates must be finite nonnegative numbers')
            if not pricing.get('currency') or not pricing.get('as_of'):
                raise ValueError('Pricing requires currency and as_of')
        options = dict(settings.get('provider_options',{}))
        forbidden = {'model','api_key','base_url','timeout','max_retries','cache','callbacks'}
        if forbidden & options.keys(): raise ValueError('Reserved provider options: '+str(forbidden & options.keys()))
        limits = settings.get('capabilities',{})
        window = limits.get('context_window')
        if not isinstance(window, int) or a.context > window or a.max_output_tokens > a.context:
            raise ValueError('Requested context/output budget exceeds the configured model capability')
        mapping = limits.get('parameter_map',{})
        for key in ['max_output_tokens','temperature','seed','think']:
            value = getattr(a,key)
            if value is None: continue
            parameter = mapping.get(key)
            if not parameter:
                raise ValueError(f'{key} is unsupported/undeclared for this model; configure null or an explicit mapping')
            if not isinstance(parameter,str) or not parameter.isidentifier() or parameter in forbidden:
                raise ValueError('Invalid or reserved mapped parameter: '+str(parameter))
            if parameter in options: raise ValueError('Duplicate common/provider parameter: '+parameter)
            options[parameter] = value
        if not mapping.get('max_output_tokens'):
            raise ValueError('An explicit output token limit mapping is required')
        return {'model':a.model,'timeout':a.model_timeout,'max_retries':0,'cache':False,
                **({'base_url':settings['base_url']} if settings.get('base_url') else {}), **options}

    def preflight(self):
        parameters = self.parameters()
        env = self.profile.settings['api_key_env']
        key = os.environ.get(env)
        if not key: raise ValueError('Missing API key environment variable: '+env)
        provider = self.profile.settings['provider']
        module, name, distribution = PROVIDERS[provider]
        if self.model_factory:
            factory = self.model_factory
            version = 'injected-test-factory'
        else:
            try:
                factory = getattr(importlib.import_module(module),name)
            except ImportError as error:
                raise RuntimeError('Install the optional provider package: '+distribution) from error
            version = importlib.metadata.version(distribution)
        # Keep key out of request/config snapshots. max_retries=0 disables wrapper retries.
        self.model = factory(**parameters, api_key=key)
        versions = {}
        for package in [distribution,'langchain-core','openai','anthropic','google-genai','langsmith']:
            try: versions[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError: pass
        return {'backend':'langchain','provider':provider,'model_metadata':{'name':self.args.model},
                'integration':{'package':distribution,'version':version},
                'installed_versions':versions,
                'context_policy':'Provider-fixed context; requested context recorded but not sent as a resizing parameter',
                'response_scope':'SDK-visible AIMessage and metadata; not the complete HTTP response',
                'implicit_retries':0,'parameters':self.profile.redact(parameters)}

    def request(self,prompt):
        return {'backend':'langchain','provider':self.profile.settings['provider'],
                'model':self.args.model,'messages':[{'role':'user','content':prompt}],
                'effective_parameters':self.profile.redact(self.parameters()),
                'requested_context':self.args.context,'profile':self.profile.snapshot()}

    def generate(self,request):
        if self.model is None: self.preflight()
        # Disable implicit external tracing; project logs remain the experiment record.
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            message = self.model.invoke(request['messages'], config={'callbacks':[]})
        result = normalize_message(message)
        result.raw = self.profile.redact(result.raw)
        result.text = self.profile.redact(result.text)
        result.reasoning = self.profile.redact(result.reasoning)
        pricing = self.profile.settings.get('pricing')
        if pricing and result.input_tokens is not None and result.output_tokens is not None:
            rates = [pricing['input_per_million'], pricing['output_per_million']]
            result.estimated_cost = {
                'amount':(result.input_tokens*rates[0]+result.output_tokens*rates[1])/1e6,
                'currency':pricing['currency'], 'price_as_of':pricing['as_of'],
                'basis':'User-configured flat rates, not a billed amount; caching/tier discounts not included',
            }
        return result
