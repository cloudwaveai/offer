"""Subprocess tests only: isolate the external TV identity authority."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
import httpx
from desktop.oa_auth import OAIdentity

original=OAIdentity.__init__

def initialize(self,**kwargs):
    def identity(request):
        if request.url.path=='/auth/me' and request.headers.get('authorization')=='Bearer offline-member-token':
            return httpx.Response(200,json={'id':7,'display_name':'Offline member','avatar':'','enabled':True,'role':'admin'})
        return httpx.Response(401,json={})
    kwargs.setdefault('transport',httpx.MockTransport(identity))
    original(self,**kwargs)

OAIdentity.__init__=initialize
