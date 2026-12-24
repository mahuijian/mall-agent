# import json
# from typing import TypedDict, Literal, Any
#
# from langgraph.checkpoint.memory import InMemorySaver
# from langgraph.constants import END, START
# from langgraph.graph import StateGraph
# from langgraph.types import interrupt, Command
# from sympy import false
#
#
# class S(TypedDict, total=False):
#     amount: float
#     result: str
#
#
# def propose(s: S) -> dict:
#     print("propose-------")
#     return {"amount": 99.0}
#
#
# def review(s: S) -> Command[Literal["execute", "__end__"]]:
#     # 恢复时会再打印一次！
#     print(">>> review 开始", json.dumps(s, ensure_ascii=false, default=str))
#     d = interrupt({"action": "create_refund", "amount": s["amount"]})
#     print("<<< 决策", d)
#     if d["type"] == "reject":
#         return Command(goto=END, update={"result": "驳回:" + d["feedback"]})
#     return Command(goto="execute", update={"amount": d.get("amount", s["amount"])})
#
#
# def execute(s: S) -> dict:
#     return {"result": f"已退款 {s['amount']} 元"}
#
#
# b = StateGraph(S)
# b.add_node("propose", propose)
# b.add_node("review", review)
# b.add_node("execute", execute)
# b.add_edge(START, "propose")
# b.add_edge("propose", "review")
# b.add_edge("execute", END)
#
# app = b.compile(checkpointer=InMemorySaver())
#
# cfg: dict[str, Any] = {"configurable": {"thread_id": "demo"}}
# print("R1", app.invoke({}, cfg))
# print("next", app.get_state(cfg).next)
# print("R2", app.invoke(Command(resume={"type": "edit", "amount": 60}), cfg))
