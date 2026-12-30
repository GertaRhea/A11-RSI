import unittest,os,io
from unittest.mock import patch
from urllib.error import HTTPError
from a11v09.s2 import openrouter_transport as t
class Network(unittest.TestCase):
    @patch.dict(os.environ,{"https_proxy":"http://127.0.0.1:8080"},clear=True)
    def test_modes(self):
        self.assertEqual(t.network_handler().proxies,{})
        os.environ["A11_OPENROUTER_NETWORK"]="system"
        self.assertEqual(t.network_handler().proxies,{"https":"http://127.0.0.1:8080"})
        self.assertTrue(any(isinstance(h,t.NoRedirects) for h in t.make_opener().handlers))
        os.environ["https_proxy"]="http://user:secret@example.com:80"
        with self.assertRaises(t.TransportError):t.network_handler()
        del os.environ["https_proxy"]
        with self.assertRaises(t.TransportError):t.network_handler()
    @patch.dict(os.environ,{"https_proxy":"http://127.0.0.1:8080","A11_OPENROUTER_NETWORK":"system"},clear=True)
    def test_connection(self):
        with patch("socket.create_connection",side_effect=OSError("offline")) as connect:
            with self.assertRaises(OSError):t.make_opener().open(t.ENDPOINT,timeout=2)
            self.assertEqual(connect.call_count,1)
            self.assertEqual(connect.call_args.args[0],("127.0.0.1",8080))
        os.environ["NO_PROXY"]="openrouter.ai"
        with self.assertRaises(t.TransportError):t.network_handler()
    def test_region(self):
        err=HTTPError(t.ENDPOINT,403,"",{},io.BytesIO(b'{"error":{"message":"This model is not available in your region."}}'))
        self.assertEqual(t.http_failure(err),"forbidden_region")
