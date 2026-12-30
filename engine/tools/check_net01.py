"""Public model directory check, no API credentials and no inference."""
import os,sys
from urllib.error import URLError
from a11v09.s2.openrouter_transport import make_opener,TransportError
print("OpenRouter network mode:",os.environ.get("A11_OPENROUTER_NETWORK","direct"))
try:
    with make_opener().open("https://openrouter.ai/api/v1/models",timeout=15) as r:
        print("Directory HTTP",r.status,"(no inference, model access not verified)")
except TransportError as e:sys.exit(e.category)
except (OSError,URLError,ValueError) as e:
    sys.exit("Network check failed: "+type(e).__name__+" "+str(getattr(e,"code","")))
