from tests.s2.helpers import Case
from a11v09.core import BudgetExhausted,RestoreConflict,IntegrityError
class Budget(Case):
    def test_S03_role_and_total(self):
        c=self.controller()
        for i in range(30):c.budget.reserve("meta","test",f"m{i}",str(i))
        for i in range(30):c.budget.reserve("task","test",f"t{i}",str(i),f"V{i//5:03d}-L1")
        self.assertEqual(c.budget.snapshot()["used"],{"total":60,"meta":30,"task":30})
        with self.assertRaises(BudgetExhausted):c.budget.reserve("meta","test","overflow","h")
    def test_S04_per_eval(self):
        c=self.controller()
        for i in range(5):c.budget.reserve("task","test",str(i),str(i),"V000-L1")
        self.assertEqual(c.budget.reserve("task","test","0","0","V000-L1")["request_id"],"R00001")
        with self.assertRaises(BudgetExhausted):c.budget.reserve("task","test","6","6","V000-L1")
        with self.assertRaises(IntegrityError):c.budget.reserve("task","test","L2","h","V000-L2")
    def test_S05_time_and_slots(self):
        now=[1000.];c=self.controller(lambda:now[0])
        c.budget.claim_l1_slot("V001");c.budget.claim_l1_slot("V001")
        self.assertEqual(c.budget.snapshot()["slots"],1)
        self.assertEqual(c.budget.reserve_finish_capacity(0,False),16260)
        c.clock.tick=lambda:c.clock.anchor_tick+43201
        now[0]+=43200;self.assertEqual(c.budget.remaining_time(),0)
        with self.assertRaises(BudgetExhausted):c.budget.reserve("meta","test","x","x")
        now[0]=0
        self.assertEqual(c.budget.remaining_time(),0)
