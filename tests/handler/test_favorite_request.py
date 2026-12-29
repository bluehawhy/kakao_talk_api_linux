"""Only exact favorite actions receive the multi-window transport budget."""
import json
from unittest import TestCase
from app.handler.favorite_request import favorite_request,FAVORITE_DEADLINE,FAVORITE_PROXY_TIMEOUT


class FavoriteRequestTests(TestCase):
    def test_exact_only(self):
        path="v1/desktop-app/rooms"
        begin={"action":"favorite_open","id":"F"*32}
        confirm={"action":"favorite_confirm","id":"C"*32,"favorite_id":"F"*32}
        cancel={**confirm,"action":"favorite_cancel"}
        for body in (begin,confirm,{**confirm,"action":"favorite_confirm_visible"},{**confirm,"action":"favorite_confirm_existing"},{**confirm,"action":"favorite_open_recent"},cancel):
            self.assertTrue(favorite_request("POST",path,json.dumps(body).encode()))
        for body in ({**begin,"query":"synthetic"},{**begin,"id":"x"},
                     {**confirm,"favorite_id":None},{**confirm,"action":"open"},
                     {"action":"favorite_confirm","id":"C"*32},{"action":"favorite_confirm_visible","id":"C"*32},[],None,{"action":[],"id":"F"*32}):
            self.assertFalse(favorite_request("POST",path,json.dumps(body).encode()))
        for method,route,body in (("GET",path,b"{}"),("POST",path+"/refresh",json.dumps(begin).encode()),
                                ("POST",path,b"x"*1025),("POST",path,b"invalid"),("POST",path,None)):
            self.assertFalse(favorite_request(method,route,body))
        self.assertLess(FAVORITE_DEADLINE,FAVORITE_PROXY_TIMEOUT)
