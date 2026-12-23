from collections import deque

from ..errors import PKVError
from ..encoding import pointer_token


def invalid(message):
    raise PKVError("INVALID_INPUT", message)


def check_parent_graph(parents):
    children = {key: [] for key in parents}
    remaining = {key: len(values) for key, values in parents.items()}
    for key, values in parents.items():
        if len(set(values)) != len(values):
            invalid("Conversation contains duplicate parent references.")
        for parent in values:
            if parent not in parents:
                invalid("Conversation references a missing parent.")
            children[parent].append(key)
    queue = deque(key for key, count in remaining.items() if count == 0)
    discovered = 0
    while queue:
        discovered += 1
        for child in children[queue.popleft()]:
            remaining[child] -= 1
            if remaining[child] == 0:
                queue.append(child)
    if discovered != len(parents):
        invalid("Conversation topology contains a cycle.")
    return children


def chatgpt_tree(row):
    mapping = row["mapping"]
    parents = {}
    for key, node in sorted(mapping.items()):
        if not key or not isinstance(node, dict) or node.get("id", key) != key:
            invalid("Invalid ChatGPT mapping node.")
        if "parent" not in node:
            invalid("ChatGPT mapping node is missing its parent field.")
        parent = node["parent"]
        if parent is not None and (not isinstance(parent, str) or not parent):
            invalid("Invalid ChatGPT parent reference.")
        parents[key] = [] if parent is None else [parent]
    children = check_parent_graph(parents)
    warnings = []
    for key, node in mapping.items():
        if "children" not in node:
            if children[key]:
                warnings.append("Sibling order unavailable for a ChatGPT mapping node.")
            continue
        listed = node["children"]
        if (
            not isinstance(listed, list)
            or any(not isinstance(child, str) for child in listed)
            or sorted(listed) != sorted(children[key])
        ):
            invalid("ChatGPT parent and child references disagree.")
        children[key] = listed

    active_node = row.get("current_node")
    if active_node is not None and (not isinstance(active_node, str) or active_node not in mapping):
        invalid("ChatGPT active node is absent from its mapping.")
    rows, topology, nearest = [], [], {}
    stack = [key for key, values in reversed(parents.items()) if not values]
    while stack:
        key = stack.pop()
        node = mapping[key]
        parent = node["parent"]
        parent_message = nearest[parent] if parent is not None else None
        message = node.get("message")
        nearest[key] = parent_message
        if message is not None:
            if not isinstance(message, dict):
                invalid("Malformed ChatGPT mapping message.")
            nearest[key] = key
            rows.append((
                key, message, [parent_message] if parent_message is not None else [],
                f"/mapping/{pointer_token(key)}/message",
            ))
        topology.append({
            "native_node_id": key, "parent_node_id": parent, "child_node_ids": children[key],
            "message_key": key if message is not None else None,
        })
        stack.extend(reversed(children[key]))
    if active_node is not None and (children[active_node] or nearest[active_node] != active_node):
        warnings.append("ChatGPT current node is not a message leaf.")
        active_message = None
    else:
        active_message = active_node
    return rows, topology, active_message, sorted(set(warnings))


def array_topology(messages, field):
    rows, native_keys = [], {}
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            invalid("A message in the conversation is not an object.")
        key = str(index)
        native = message.get("id") or message.get("uuid") or message.get("message_id")
        if native is not None:
            if not isinstance(native, str) or not native or native in native_keys:
                invalid("Invalid or duplicate native message ID.")
            native_keys[native] = key
        rows.append((key, message, native, f"/{field}/{index}"))
    graph = {}
    result = []
    known = False
    for key, message, _, pointer in rows:
        single = message.get("parent_uuid", message.get("parent_id"))
        native_parents = message.get("parent_ids", [] if single is None else [single])
        known |= any(name in message for name in ("parent_ids", "parent_uuid", "parent_id"))
        if not isinstance(native_parents, list) or any(
            not isinstance(parent, str) or parent not in native_keys for parent in native_parents
        ):
            invalid("Conversation references a missing or invalid parent.")
        graph[key] = [native_keys[parent] for parent in native_parents]
        result.append((key, message, graph[key], pointer))
    check_parent_graph(graph)
    return result, native_keys, known
