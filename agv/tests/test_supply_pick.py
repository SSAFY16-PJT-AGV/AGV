import unittest
from types import SimpleNamespace
from agv.task.supply_pick import search_decision, run_pick
from agv.task.onboard_command_cycle import OnboardCommandCycle
from agv.task.model import Task, SlotView, ShelfView
from agv.perception.shelf import ShelfLayout, load_config


def marker(i,x,y):
    return SimpleNamespace(id=i,center=(x,y),side_px=70,hamming=0)


class SupplyTests(unittest.TestCase):
    def test_wrong_side_cannot_authorize_grip(self):
        self.assertEqual(search_decision([marker(4,590,60)],360),'raise')
        side=[marker(2,48,239),marker(3,340,236),marker(4,582,231)]
        self.assertEqual(search_decision(side,360),'left_out_of_view')
        self.assertEqual(search_decision(side+[marker(30,350,136)],360),'left_out_of_view')
        self.assertEqual(search_decision(side+[marker(5,590,240)],360),'wrong_shelf')

    def test_require_unique_matching_box_above_slot(self):
        pair=[marker(1,150,240),marker(30,155,112)]
        self.assertEqual(search_decision(pair,360),'candidate')
        self.assertEqual(search_decision(pair+pair,360),'ambiguous')
        self.assertNotEqual(search_decision([pair[0],marker(30,400,100)],360),'candidate')
        self.assertNotEqual(search_decision([pair[0],marker(30,120,255)],360),'candidate')

    def test_no_grip_without_matching_calibration_or_independent_lift(self):
        task=Task('load','N01',1,'milk')
        slot=SlotView(1,'milk',30,[170,0,120],0)
        layout=ShelfLayout(load_config(robot='physical-1'))
        view=ShelfView('N01',True,{1:slot},{},None)
        calls=[]
        def stage(name,cmd,sample):
            calls.append(name)
            return dict(status='observed',independently_confirmed=False)
        frames=iter(range(1,15))
        read=lambda:dict(sequence=next(frames))
        result=run_pick(task,layout,view,None,stage,read)
        self.assertEqual(result['reason'],'calibration_required')
        self.assertEqual(calls,[])
        self.assertFalse(run_pick(task,layout,view,lambda cmd,s:False,stage,read)['lifted'])
        self.assertEqual(calls,[])
        result=run_pick(task,layout,view,lambda cmd,s:True,stage,read)
        self.assertEqual(calls,list(OnboardCommandCycle.PICK))
        self.assertFalse(result['lifted'])
