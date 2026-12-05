"""把 XMind（Zen/2020+ 的 content.json 格式）导出成缩进 Markdown 大纲。

用法：
    python scripts/dump_xmind.py outline.xmind > out.md
"""

import json
import sys
import zipfile


def topic_text(topic: dict) -> str:
    """标题 + 标签 + 备注，拼成一行。"""
    title = (topic.get("title") or "").strip()

    labels = topic.get("labels") or []
    if labels:
        title += "  " + " ".join(f"`{x}`" for x in labels)

    markers = topic.get("markers") or []
    if markers:
        title += "  " + " ".join(f"[{m.get('markerId', '')}]" for m in markers)

    note = ((topic.get("notes") or {}).get("plain") or {}).get("content")
    if note and note.strip():
        title += "\n" + "\n".join("  > " + line for line in note.strip().splitlines())
    return title


def walk(topic: dict, depth: int, out: list):
    text = topic_text(topic)
    if text:
        if depth == 0:
            out.append(f"# {text}")
        else:
            indent = "  " * (depth - 1)
            out.append(f"{indent}- {text}")

    children = (topic.get("children") or {}).get("attached") or []
    for child in children:
        walk(child, depth + 1, out)

    # 游离主题（summary / callout 等）也一并输出
    detached = (topic.get("children") or {}).get("detached") or []
    for child in detached:
        walk(child, depth + 1, out)


def main(path: str):
    with zipfile.ZipFile(path) as z:
        data = json.loads(z.read("content.json").decode("utf-8"))

    out: list[str] = []
    for sheet in data:
        out.append(f"\n<!-- sheet: {sheet.get('title', '')} -->")
        root = sheet.get("rootTopic")
        if root:
            walk(root, 0, out)
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
