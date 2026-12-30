import sys,os,ipaddress
os.environ["OTEL_SDK_DISABLED"]="true"
os.environ["DO_NOT_TRACK"]="1"
def guard(event,args):
    if event in ("socket.connect","socket.getaddrinfo"):
        address=args[1] if event=="socket.connect" else args[0]
        host=address[0] if isinstance(address,tuple) else address
        if not isinstance(host,str):return
        if event=="socket.connect" and not isinstance(address,tuple):return
        if host.lower() in ("localhost","localhost.localdomain"):return
        try: allowed=ipaddress.ip_address(host).is_loopback
        except ValueError:allowed=False
        if not allowed:raise OSError("RC02 offline guard denied external network")
sys.addaudithook(guard)
