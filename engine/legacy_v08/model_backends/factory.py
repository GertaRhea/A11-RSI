from .base import ModelProfile
from .langchain_chat import LangChainBackend
from .ollama_native import OllamaNativeBackend


def profile_for(args):
    path = getattr(args,'model_config',None)
    if path: return ModelProfile.load(path)
    return ModelProfile({'schema_version':1,'backend':'ollama_native','provider':'ollama',
                         'model':args.model,'base_url':getattr(args,'ollama_url','http://127.0.0.1:11435')})


def create_backend(args,rpc,model_factory=None):
    profile = profile_for(args)
    if profile.settings['backend']=='ollama_native':
        return OllamaNativeBackend(args,profile,rpc)
    return LangChainBackend(args,profile,model_factory=model_factory)
