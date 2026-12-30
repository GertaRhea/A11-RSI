"""API keys are retained only by the trusted controller/role transport."""
import os
API_NAMES=("OPENROUTER_API_KEY","DEEPSEEK_API_KEY","KAGGLE_KEY","KAGGLE_API_TOKEN")
def non_api_env():
    return {k:v for k,v in os.environ.items() if k.upper() not in API_NAMES}
def unset_property():
    return "--property=UnsetEnvironment="+" ".join(API_NAMES)
