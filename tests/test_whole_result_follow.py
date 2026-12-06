"""Exact owner-reported whole-result follow commands, with no network."""
import unittest
from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge
from tumblrkit.conversation import bulk_follow_request
from tests.test_result_operations import ReadAdapter

class ManyRead(ReadAdapter):
    def perform(self,action,target,payload):
        self.calls.append((action,target))
        return {"verified":True,"rows":[{"blog":"blog"+str(i),"candidate_id":"blog"+str(i)+":1",
             "title":"sample","type":"text","url":"https://blog"+str(i)+".tumblr.com/post/1"} for i in range(60)]}

class Engagement:
    def __init__(self):
        self.calls=[]
    def preview(self,action,target):
        if target=="blog2":raise ValueError("engagement_target_missing")
        return {"blog":target}
    def perform(self,action,target,payload):
        self.calls.append(target)
        return {"verified":True,"rows":[{"name":target,"status":"verified"}]}

class WholeResultFollowTests(unittest.TestCase):
    def test_exact_owner_phrases_and_negation(self):
        for text in ("フォロしてないところはすべてフォロしろ","全部フォロしろよ",
                     "未フォローのブログをすべてフォローして","まだフォローしていないブログだけフォローして"):
            self.assertEqual(bulk_follow_request(text),("all",None),text)
        for text in ("全部フォローしないで","未フォローを全部フォローするな","フォローしてないところはどこ？"):
            self.assertNotEqual(bulk_follow_request(text),("all",None),text)

    def test_whole_observed_result_over_fifty_and_exact_repeat_confirmation(self):
        engagement=Engagement()
        assistant=Assistant(bridge=Bridge({"tumblr":ManyRead(),"engagement":engagement}),providers=[])
        first=assistant.turn(selected_action="tumblr.discover",selected_target="tag:art",session_id="owner")
        self.assertEqual(first["state"],"completed",first)
        proposal=assistant.turn("フォロしてないところはすべてフォロしろ",request_id=first["context_id"],session_id="owner")
        self.assertEqual(proposal["state"],"confirmation_required",proposal)
        self.assertIn("59件",proposal["text"])
        self.assertEqual(engagement.calls,[])
        result=assistant.turn("全部フォロしろよ",request_id=proposal["request_id"],session_id="owner")
        for _ in range(60):
            if result["state"]!="input_required":break
            result=assistant.turn("続ける",request_id=result["request_id"],session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(engagement.calls,["blog"+str(i) for i in range(60) if i!=2])

    def test_no_scope_never_falls_back_to_global_store(self):
        engagement=Engagement()
        assistant=Assistant(bridge=Bridge({"engagement":engagement}),providers=[])
        result=assistant.turn("全部フォロしろよ",session_id="owner")
        self.assertNotEqual(result["state"],"confirmation_required")
        self.assertEqual(engagement.calls,[])

    def test_current_snapshot_excludes_older_search_history_and_empty_is_not_all(self):
        engagement=Engagement()
        assistant=Assistant(bridge=Bridge({"engagement":engagement}),providers=[])
        assistant.dialog["last_rows"]=[{"blog":"older","result_index":1},{"blog":"current","result_index":2}]
        assistant.dialog["result_snapshot"]=[{"blog":"current","result_index":2}]
        proposed=assistant._natural_bulk_follow("all",None)
        self.assertEqual(proposed["state"],"confirmation_required",proposed)
        self.assertEqual(assistant.pending[proposed["request_id"]]["names"],["current"])
        assistant.dialog["result_snapshot"]=[]
        empty=assistant._natural_bulk_follow("all",None)
        self.assertNotEqual(empty["state"],"confirmation_required")
        self.assertEqual(engagement.calls,[])

    def test_same_source_pages_accumulate_but_new_source_does_not_expand_scope(self):
        engagement=Engagement()
        assistant=Assistant(bridge=Bridge({"engagement":engagement}),providers=[])
        def view(source,names):
            return {"view":{"action":"tumblr.discover","next_target":source,"rows":[{"blog":name,"candidate_id":name+":1","title":name} for name in names]}}
        assistant._remember_result(view("tag:art",["one","two"]))
        assistant._remember_result(view("tag:art",["two","three"]))
        self.assertEqual([r["blog"] for r in assistant.dialog["result_snapshot"]],["one","two","three"])
        assistant._remember_result(view("tag:new",["four"]))
        proposed=assistant._natural_bulk_follow("all",None)
        self.assertEqual(assistant.pending[proposed["request_id"]]["names"],["four"])
        self.assertEqual(engagement.calls,[])
