import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import (
    REMOVE_ALL_MESSAGES,
    MessagesState,
    add_messages,
)


def test_add_messages_appends_new_messages():
    left = [HumanMessage(content="Hello", id="1")]
    right = [AIMessage(content="Hi there!", id="2")]

    merged = add_messages(left, right)

    assert len(merged) == 2
    assert merged[0].content == "Hello"
    assert merged[1].content == "Hi there!"


def test_add_messages_updates_existing_message_by_id():
    left = [HumanMessage(content="Hello", id="1")]
    right = [HumanMessage(content="Hello again", id="1")]

    merged = add_messages(left, right)

    assert len(merged) == 1
    assert merged[0].id == "1"
    assert merged[0].content == "Hello again"


def test_add_messages_coerces_tuples_and_single_message():
    merged = add_messages([("user", "Hi")], ("assistant", "Welcome!"))

    assert len(merged) == 2
    assert isinstance(merged[0], HumanMessage)
    assert isinstance(merged[1], AIMessage)
    assert merged[1].content == "Welcome!"


def test_add_messages_removes_by_id_and_raises_on_missing_id():
    left = [
        HumanMessage(content="First", id="1"),
        AIMessage(content="Second", id="2"),
    ]
    merged = add_messages(left, [RemoveMessage(id="1")])

    assert [m.id for m in merged] == ["2"]

    with pytest.raises(ValueError, match="doesn't exist"):
        add_messages(left, [RemoveMessage(id="missing-id")])


def test_add_messages_remove_all():
    left = [
        HumanMessage(content="First", id="1"),
        AIMessage(content="Second", id="2"),
    ]
    merged = add_messages(left, [RemoveMessage(id=REMOVE_ALL_MESSAGES)])

    assert merged == []


def test_messages_state_in_state_graph():
    def reply_node(state: MessagesState):
        return {"messages": [AIMessage(content=f"Echo: {state['messages'][-1].content}")]}

    graph = StateGraph(MessagesState)
    graph.add_node("reply", reply_node)
    graph.add_edge(START, "reply")
    graph.add_edge("reply", END)
    app = graph.compile()

    result = app.invoke({"messages": [HumanMessage(content="Book haircut")]})

    assert len(result["messages"]) == 2
    assert result["messages"][1].content == "Echo: Book haircut"
