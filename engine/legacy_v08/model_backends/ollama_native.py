from .base import GenerationResult


class OllamaNativeBackend:
    def __init__(self, args, profile, rpc):
        self.args, self.profile, self.rpc = args, profile, rpc

    def preflight(self):
        tags = self.rpc('/api/tags')
        model = next((m for m in tags.get('models',[]) if m.get('name') == self.args.model), None)
        if model is None: raise ValueError('Model absent from Ollama: '+self.args.model)
        expected = self.profile.settings.get('expected_digest')
        if expected and model.get('digest') != expected:
            raise ValueError('Ollama model digest differs from profile')
        return {'backend':'ollama_native','provider':'ollama','model_metadata':model,
                'ollama_version':self.rpc('/api/version')}

    def request(self, prompt):
        a = self.args
        return {'model':a.model,'messages':[{'role':'user','content':prompt}],
                'stream':False,'think':a.think,'options':{'num_ctx':a.context,
                    'num_predict':a.max_output_tokens,'temperature':a.temperature,'seed':a.seed}}

    def generate(self, request):
        raw = self.rpc('/api/chat', request)
        message = raw.get('message',{})
        duration, count = raw.get('eval_duration',0), raw.get('eval_count',0)
        return GenerationResult(message.get('content',''),message.get('thinking'),raw.get('done_reason'),
            raw.get('prompt_eval_count'),raw.get('eval_count'),None,raw,
            round(count*1e9/duration,3) if duration else None,
            error=str(raw['error']) if raw.get('error') else (
                'Ollama did not report a completed response' if raw.get('done') is not True else None),
            returned_model=raw.get('model'))
