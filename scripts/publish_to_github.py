"""把当前项目发布到 GitHub：创建仓库 + 一次性提交全部文件（无需本地 git）。

用法（token 从环境变量 GH_TOKEN 读取，或 --token 传入）：
  set GH_TOKEN=ghp_xxx        # Windows
  python scripts/publish_to_github.py --repo my-quant-system --public
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

API = "https://api.github.com"
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "env", "node_modules",
             "output", ".idea", ".vscode", ".streamlit", "trae-browser-screenshots"}
MAX_FILE_SIZE = 1024 * 1024  # 1MB，超过则跳过（避免大文件）


def _request(method: str, url: str, token: str, data: Optional[dict] = None) -> Tuple[int, dict]:
    body = json.dumps(data).encode("utf-8") if data is not None else None

    last_err: Optional[Exception] = None
    for attempt in range(5):
        req = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "trae-publish",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode("utf-8")
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"message": raw}
        except Exception as e:  # 网络瞬断：RemoteDisconnected / timeout / URLError
            last_err = e
            wait = 2 ** attempt
            print(f"  网络异常，{wait}s 后重试 ({attempt + 1}/5): {type(e).__name__}")
            time.sleep(wait)
    raise RuntimeError(f"请求失败（已重试 5 次）: {last_err}")


def get_user(token: str) -> str:
    code, data = _request("GET", f"{API}/user", token)
    if code != 200:
        raise RuntimeError(f"获取用户失败 ({code}): {data.get('message')}")
    return data["login"]


def repo_exists(token: str, owner: str, repo: str) -> bool:
    code, _ = _request("GET", f"{API}/repos/{owner}/{repo}", token)
    return code == 200


def create_repo(token: str, name: str, description: str, public: bool) -> dict:
    code, data = _request("POST", f"{API}/user/repos", token, {
        "name": name,
        "description": description,
        "private": not public,
        "auto_init": False,
    })
    if code not in (200, 201):
        raise RuntimeError(f"创建仓库失败 ({code}): {data.get('message')}")
    return data


def gather_files(root: Path) -> List[Path]:
    files: List[Path] = []
    skipped_workflows = 0
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        # GitHub 要求 workflow scope 才能通过 API 写 .github/workflows/*，
        # 普通 repo token 会返回 404；此类文件请改用 GitHub 连接器或网页提交。
        if rel.parts[:2] == (".github", "workflows"):
            skipped_workflows += 1
            continue
        if p.stat().st_size > MAX_FILE_SIZE:
            print(f"  跳过（过大）: {rel}")
            continue
        files.append(p)
    if skipped_workflows:
        print(f"  跳过 {skipped_workflows} 个 workflow 文件（需 workflow scope，改用连接器提交）")
    return sorted(files)


def create_blob(token: str, owner: str, repo: str, content: bytes) -> str:
    code, data = _request("POST", f"{API}/repos/{owner}/{repo}/git/blobs", token, {
        "content": base64.b64encode(content).decode("ascii"),
        "encoding": "base64",
    })
    if code not in (200, 201):
        raise RuntimeError(f"创建 blob 失败 ({code}): {data.get('message')}")
    return data["sha"]


def create_tree(token: str, owner: str, repo: str, entries: List[dict]) -> str:
    code, data = _request("POST", f"{API}/repos/{owner}/{repo}/git/trees", token, {"tree": entries})
    if code not in (200, 201):
        raise RuntimeError(f"创建 tree 失败 ({code}): {data.get('message')}")
    return data["sha"]


def create_commit(token: str, owner: str, repo: str, tree_sha: str,
                  parents: List[str], message: str) -> str:
    payload = {"tree": tree_sha, "message": message}
    if parents:
        payload["parents"] = parents
    code, data = _request("POST", f"{API}/repos/{owner}/{repo}/git/commits", token, payload)
    if code not in (200, 201):
        raise RuntimeError(f"创建 commit 失败 ({code}): {data.get('message')}")
    return data["sha"]


def create_or_update_ref(token: str, owner: str, repo: str, branch: str, commit_sha: str) -> None:
    ref = f"refs/heads/{branch}"
    code, data = _request("GET", f"{API}/repos/{owner}/{repo}/git/{ref}", token)
    if code == 200:
        code, data = _request("PATCH", f"{API}/repos/{owner}/{repo}/git/{ref}", token,
                              {"sha": commit_sha, "force": True})
        if code not in (200, 201):
            raise RuntimeError(f"更新 ref 失败 ({code}): {data.get('message')}")
    else:
        code, data = _request("POST", f"{API}/repos/{owner}/{repo}/git/refs", token,
                              {"ref": ref, "sha": commit_sha})
        if code not in (200, 201):
            raise RuntimeError(f"创建 ref 失败 ({code}): {data.get('message')}")


def main() -> int:
    parser = argparse.ArgumentParser(description="发布项目到 GitHub（无需 git CLI）")
    parser.add_argument("--repo", default="multi-factor-quant-us-trading", help="仓库名")
    parser.add_argument("--token", default=os.environ.get("GH_TOKEN", ""))
    parser.add_argument("--public", action="store_true", default=True)
    parser.add_argument("--private", action="store_true")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args()

    if not args.token:
        print("错误：未提供 token。请设置环境变量 GH_TOKEN 或 --token", file=sys.stderr)
        return 1
    public = not args.private

    owner = get_user(args.token)
    print(f"当前用户: {owner}")

    if repo_exists(args.token, owner, args.repo):
        print(f"仓库已存在: {owner}/{args.repo}，将在其基础上提交。")
    else:
        desc = ("多因子量化美股交易可视化系统：多策略Agent协同 + AI交易员统一编排 "
                "+ 1%回撤风控 + 一键触发 + Streamlit看板")
        create_repo(args.token, args.repo, desc, public)
        print(f"已创建仓库: {owner}/{args.repo} ({'public' if public else 'private'})")

    root = Path(args.root).resolve()
    files = gather_files(root)
    print(f"待上传文件数: {len(files)}")

    entries: List[dict] = []
    for i, f in enumerate(files, 1):
        rel = f.relative_to(root).as_posix()
        content = f.read_bytes()
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            print(f"  跳过（非文本）: {rel}")
            continue
        sha = create_blob(args.token, owner, args.repo, content)
        entries.append({"path": rel, "mode": "100644", "type": "blob", "sha": sha})
        if i % 10 == 0 or i == len(files):
            print(f"  blob {i}/{len(files)}: {rel}")

    # 取父提交，并保留远端 workflow（repo token 无权重新上传，但不能因此删除）
    parents: List[str] = []
    code, ref_data = _request("GET", f"{API}/repos/{owner}/{args.repo}/git/ref/heads/main", args.token)
    if code == 200:
        parents = [ref_data["object"]["sha"]]
        code, base_tree = _request(
            "GET", f"{API}/repos/{owner}/{args.repo}/git/trees/{parents[0]}?recursive=1", args.token
        )
        if code != 200:
            raise RuntimeError(f"读取远端 tree 失败 ({code}): {base_tree.get('message')}")
        preserved = 0
        for item in base_tree.get("tree", []):
            if item.get("type") == "blob" and item.get("path", "").startswith(".github/workflows/"):
                entries.append({"path": item["path"], "mode": item["mode"], "type": "blob", "sha": item["sha"]})
                preserved += 1
        if preserved:
            print(f"  保留远端 workflow 文件: {preserved} 个")

    tree_sha = create_tree(args.token, owner, args.repo, entries)

    commit_sha = create_commit(
        args.token, owner, args.repo, tree_sha, parents,
        "feat: 初始化多因子量化美股交易可视化系统\n\n"
        "- 多策略 Agent（动量/均值回归/多因子/因子轮动）协同\n"
        "- AI 交易员统一编排 + 事件总线\n"
        "- 1% 回撤熔断 + 单笔风险 sizing + 止损止盈\n"
        "- 模拟盘 Broker，预留实盘接口\n"
        "- Streamlit 可视化看板 + 一键触发\n",
    )
    create_or_update_ref(args.token, owner, args.repo, "main", commit_sha)

    url = f"https://github.com/{owner}/{args.repo}"
    print(f"\n✅ 发布成功！仓库地址: {url}")
    print(f"   commit: {commit_sha[:10]}  文件数: {len(entries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
