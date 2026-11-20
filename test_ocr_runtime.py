import sys,unittest
from types import SimpleNamespace
from unittest.mock import patch
from video_analyzer import configure_ocr_cpu_runtime

class OcrRuntimeTests(unittest.TestCase):
    def test_sleeping_session_factory_is_idempotent_and_preserves_original_options(self):
        class Options:
            def __init__(self):self.values={};self.graph_policy='original'
            def add_session_config_entry(self,key,value):self.values[key]=value
        calls=[]
        class Adapter:
            @staticmethod
            def _init_sess_opts(config):calls.append(config);return Options()
        module=SimpleNamespace(OrtInferSession=Adapter)
        with patch.dict(sys.modules,{'rapidocr.inference_engine.onnxruntime.main':module}):
            configure_ocr_cpu_runtime();factory=Adapter._init_sess_opts
            configure_ocr_cpu_runtime();self.assertIs(factory,Adapter._init_sess_opts)
            option=factory({'intra_op_num_threads':2})
            self.assertEqual(calls,[{'intra_op_num_threads':2}])
            self.assertEqual(option.graph_policy,'original')
            self.assertEqual(option.values,{'session.intra_op.allow_spinning':'0','session.inter_op.allow_spinning':'0'})

if __name__=='__main__':unittest.main()
