import hashlib
import json
import os
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit


SECRET_KEYS = {'api_key', 'authorization', 'access_token', 'password', 'secret', 'token'}
GENERATION_FLAGS = {'think':['--think','--no-think'], 'context':['--context'],
    'max_output_tokens':['--max-output-tokens'], 'temperature':['--temperature'],
    'seed':['--seed'], 'model_timeout':['--model-timeout']}


def classify_error(error):
    status = getattr(error, 'status_code', None)
    if status == 429: return 'rate_limit'
    if status in [401,403]: return 'authentication'
    if 'timeout' in type(error).__name__.lower(): return 'timeout'
    if 'connection' in type(error).__name__.lower(): return 'connection'
    if status and status >= 500: return 'provider_server'
    return 'provider_or_request_error'


def is_secret_key(key):
    normalized = key.lower().replace('-','_')
    return normalized in SECRET_KEYS or normalized.endswith(('_api_key','_access_token'))


@dataclass
class ModelProfile:
    settings: dict
    path: Path | None = None

    @classmethod
    def load(cls, path, allow_disabled=False):
        path = Path(path).expanduser().resolve()
        data = json.loads(path.read_text())
        if data.get('schema_version') != 1 or data.get('backend') not in ['ollama_native','langchain']:
            raise ValueError('Invalid model profile schema/backend')
        if not data.get('enabled', True) and not allow_disabled:
            raise ValueError('Example model profile is disabled; configure and enable a copy first')
        if not isinstance(data.get('model'), str) or not data['model'].strip():
            raise ValueError('Model id must be nonempty')
        if data.get('max_retries', 0) != 0:
            raise ValueError('Implicit retries must be 0; each failed generation consumes one call')
        def check(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if is_secret_key(key):
                        raise ValueError('Credentials must be environment references, never profile values')
                    check(item)
            elif isinstance(value, list):
                for item in value: check(item)
        check(data)
        for key,value in data.get('generation',{}).items():
            if key not in GENERATION_FLAGS:
                raise ValueError('Unknown common generation parameter: '+key)
            if key in ['context','max_output_tokens','model_timeout']:
                if not isinstance(value,(int,float)) or not math.isfinite(value) or value <= 0:
                    raise ValueError('Generation limit must be positive: '+key)
            elif key=='think' and value is not None and not isinstance(value,bool):
                raise ValueError('think must be boolean or null')
            elif key=='seed' and value is not None and not isinstance(value,int):
                raise ValueError('seed must be integer or null')
            elif key=='temperature' and value is not None and (
                not isinstance(value,(int,float)) or not math.isfinite(value) or value < 0):
                raise ValueError('temperature must be nonnegative or null')
        if data.get('base_url'):
            url = urlsplit(data['base_url'])
            if url.scheme not in ['http','https'] or not url.hostname or url.username or url.password or url.query:
                raise ValueError('base_url must be HTTP(S), with no credentials or query parameters')
        if data['backend'] == 'langchain' and not data.get('api_key_env'):
            raise ValueError('LangChain profile requires api_key_env')
        return cls(data, path)

    def apply(self, args, explicit_flags=()):
        args.model = self.settings['model']
        if self.settings['backend'] == 'ollama_native':
            args.ollama_url = self.settings.get('base_url', args.ollama_url)
        for key, value in self.settings.get('generation', {}).items():
            if key not in GENERATION_FLAGS:
                raise ValueError('Unknown common generation parameter: '+key)
            if not any(flag in explicit_flags for flag in GENERATION_FLAGS[key]):
                setattr(args, key, value)

    @property
    def protected_files(self):
        return [self.path] if self.path else []

    def secrets(self):
        value = os.environ.get(self.settings.get('api_key_env', ''), '')
        return [value] if value else []

    def redact(self, value):
        if isinstance(value, dict):
            return {key: '[REDACTED]' if is_secret_key(key) else self.redact(item)
                    for key, item in value.items()}
        if isinstance(value, list): return [self.redact(item) for item in value]
        if isinstance(value, str):
            for secret in self.secrets(): value = value.replace(secret, '[REDACTED]')
        return value

    def snapshot(self):
        return {'profile_path':str(self.path) if self.path else None,
                'profile_sha256':hashlib.sha256(self.path.read_bytes()).hexdigest() if self.path else None,
                'settings':self.redact(self.settings)}


@dataclass
class GenerationResult:
    text: str
    reasoning: str | None
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    raw: dict
    tokens_per_second: float | None = None
    estimated_cost: dict | None = None
    error: str | None = None
    returned_model: str | None = None

    def normalized(self):
        result = asdict(self)
        result.pop('raw')
        return result
