import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

from app.uia.native_history_bottom import viewport_spec,probe_history_bottom


class NativeBottomTests(unittest.TestCase):
    def setUp(self):
        self.geo=(10,20,400,640)
        self.composer=[4,12,510,376,90,50004,1,1,0,0,48]
        self.row=[3,2,85,396,423,50008,1,1,0,0,48]
        self.data={"bounds":self.geo,"native_geometry":self.geo,"rows":[self.row,self.composer]}
        self.focus=SimpleNamespace(window=1,pid=2,process_start="3",title="synthetic")
        self.hybrid=Mock()

    def spec(self):
        return viewport_spec(self.data,self.composer,self.geo)

    def test_spec_and_scope(self):
        self.assertEqual(self.spec(),"10,20,410,660,12,105,408,528,50008,530")
        self.data["rows"].append(list(self.row))
        self.assertIsNone(self.spec())
        self.data["rows"].pop()
        self.row[10]=0
        self.assertIsNone(self.spec())
        self.row[10]=48
        self.data["bounds"]=(11,20,400,640)
        self.assertIsNone(self.spec())
        self.data["bounds"]=self.geo
        self.row[4]=500
        self.assertIsNone(self.spec())
        self.row[4]=423
        self.composer[10]=0
        self.assertIsNone(self.spec())

    def test_probe_fixed_tri_state_and_recheck(self):
        def invoke():
            return probe_history_bottom(self.hybrid,self.focus,self.geo,self.data,self.composer,Mock(),
                                        deadline=time.monotonic()+4)
        with patch("app.uia.native_history_bottom._geometry",return_value=self.geo), \
             patch("app.uia.native_history_bottom._run") as run:
            for receipt,expected in ((b"history_bottom at_bottom\n",True),
                                     (b"history_bottom not_scrollable\r\n",True),
                                     (b"history_bottom not_at_bottom\r\n",False),
                                     (b"history_bottom scroll_provider_unavailable\n",None),
                                     (b"history_bottom at_bottom\nextra\n",None)):
                run.return_value=receipt
                self.assertIs(invoke(),expected)
            self.assertEqual(run.call_args.args[2],"probe_history_bottom")
        with patch("app.uia.native_history_bottom._geometry",side_effect=[self.geo,(1,2,400,640)]), \
             patch("app.uia.native_history_bottom._run",return_value=b"history_bottom at_bottom\n"):
            self.assertIsNone(invoke())
        self.hybrid.desktop.press.assert_not_called()
        self.hybrid.desktop.scroll.assert_not_called()


if __name__=="__main__":
    unittest.main()
