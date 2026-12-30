import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from a11v09.core import save,digest,IntegrityError,AdmissionError,sha
from a11v09.s2.requalification import original_cases,ensure_receipt
class Rebind(unittest.TestCase):
 def test_exact_cases_new_boot(self):
  with tempfile.TemporaryDirectory() as d:
   work=Path(d);folder=work/'versions/V001/harness/tools';folder.mkdir(parents=True);code=folder/'a.py';code.write_text('def run(x): return x\n')
   cases={'normal':{'input':1,'expected':1},'boundary':{'input':2,'expected':2},'special':{'input':3,'expected':3}}
   save(work/'decisions/D0001/change-0.json',{'extension_cases':[{'kind':'tool','id':'a','cases':cases}]})
   spec={'kind':'tools','id':'a','code':'a.py','sha256':sha(code),'contract':{'input':{},'output':{}}};con=dict(spec['contract'],kind='tool',source_sha256=sha(code));old={'status':'passed','identity':'old','contract_hash':digest(con),'source_sha256':sha(code),'tests_hash':digest(list(cases.values()))}; c=SimpleNamespace(work=work,vm=SimpleNamespace(root=work/'versions'),persist=lambda:None)
   runner=SimpleNamespace(identity='new');calls=[]
   def admit(dest,data,contract,tests):
    calls.append(tests);return dict(old,identity='new')
   runner.admit=admit
   self.assertEqual(ensure_receipt(c,'V001',spec,old,runner)['identity'],'new');self.assertEqual(ensure_receipt(c,'V001',spec,old,runner)['identity'],'new');self.assertEqual(len(calls),1)
   with self.assertRaises(AdmissionError):original_cases(c,'tool','a','wrong')
if __name__=='__main__':unittest.main()
