"""GitHub token 配置助手：校验 PAT 权限 → 可选持久化到用户环境变量 → 可选直接推送。

用法（在仓库根目录执行）：

    python scripts/setup_github_token.py
        交互式粘贴 token，只做校验并打印各平台的持久化命令（不落盘）

    python scripts/setup_github_token.py --save
        校验后写入当前用户的 GH_TOKEN 环境变量（Windows: setx；Unix: ~/.profile）

    python scripts/setup_github_token.py --save --push
        校验 → 持久化 → 立即调用 publish_to_github.py 推送

    # 非交互（CI / 脚本），token 从环境变量或参数读取
    python scripts/setup_github_token.py --token-env MY_GH_TOKEN --push

安全约定：
- 输入默认不回显；输出中 token 一律脱敏，只显示首尾各 4 位；
- 不会把 token 写入仓库内任何文件；
- 缺少 repo 权限会直接报错；缺少 workflow 权限会给出明确警告。
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
DEFAULT_REPO = "multi-factor-quant-us-trading"


def mask(token: str) -> str:
    if len(token) <= 12:
        return "*" * len(token)
    return f"{token[:4]}{'*' * 8}{token[-4:]}"


def api_get(path: str, token: str):
    req = urllib.request.Request(
        f"{API}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "trae-token-setup",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode("utf-8")
        return (json.loads(raw) if raw else {}), r.headers.get("X-OAuth-Scopes", "")


def validate(token: str) -> tuple[str, str]:
    """返回 (login, scopes)。失败抛 RuntimeError。"""
    try:
        user, scopes = api_get("/user", token)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("token 无效（401 Bad credentials）：请确认复制了完整内容且未过期。")
        raise RuntimeError(f"校验失败（HTTP {e.code}）。") from e
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"网络异常：{type(e).__name__}: {e}") from e
    login = user.get("login", "?")
    return login, scopes


def check_scopes(scopes: str) -> list[str]:
    """返回警告列表；致命问题抛 RuntimeError。"""
    if not scopes:  # 细粒度 token 无此响应头
        return ["未返回 scope 头（可能是 fine-grained token），将依赖实际接口权限判断。"]
    items = {s.strip() for s in scopes.split(",") if s.strip()}
    if "repo" not in items:
        raise RuntimeError(f"token 缺少 repo 权限（当前 scope: {scopes or '无'}）。")
    warns = []
    if "workflow" not in items:
        warns.append("缺少 workflow 权限：无法通过 API 创建/更新 .github/workflows/* 文件。")
    return warns


def check_repo_access(owner: str, repo: str, token: str) -> list[str]:
    """仓库已存在时，检查是否有写入权限。"""
    try:
        data, _ = api_get(f"/repos/{owner}/{repo}", token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return [f"仓库 {owner}/{repo} 不存在：推送时将自动创建（需 repo 权限）。"]
        return [f"读取仓库失败（HTTP {e.code}），跳过写入权限检查。"]
    perms = data.get("permissions", {}) or {}
    if perms.get("push"):
        return []
    return [f"当前 token 对 {owner}/{repo} 没有 push 权限。"]


def persist_windows(token: str) -> None:
    res = subprocess.run(["setx", "GH_TOKEN", token], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"setx 失败：{res.stderr.strip() or res.stdout.strip()}")
    print("已写入用户环境变量 GH_TOKEN（新开的终端生效）。")


def persist_unix(token: str) -> None:
    profile = Path.home() / ".profile"
    marker = "# >>> GH_TOKEN (multi-factor-quant) >>>"
    block = f'{marker}\nexport GH_TOKEN="{token}"\n# <<< GH_TOKEN <<<\n'
    text = profile.read_text(encoding="utf-8") if profile.exists() else ""
    if marker in text:
        print(f"{profile} 中已存在 GH_TOKEN 配置，跳过写入（如需更新请先手动删除旧块）。")
        return
    with open(profile, "a", encoding="utf-8") as f:
        f.write(("\n" if text and not text.endswith("\n") else "") + block)
    print(f"已追加 GH_TOKEN 到 {profile}（重新登录或 source 后生效）。")


def persist(token: str) -> None:
    system = platform.system().lower()
    if system == "windows":
        persist_windows(token)
    else:
        persist_unix(token)


def run_push(token: str, repo: str, public: bool) -> int:
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts" / "publish_to_github.py"
    if not script.exists():
        print("未找到 scripts/publish_to_github.py，跳过推送。", file=sys.stderr)
        return 1
    env = os.environ.copy()
    env["GH_TOKEN"] = token
    cmd = [sys.executable, str(script), "--repo", repo]
    cmd.append("--public" if public else "--private")
    print(f"开始推送：{' '.join(cmd[1:])}")
    return subprocess.call(cmd, cwd=str(root), env=env)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="GitHub token 配置助手")
    p.add_argument("--token", default=None, help="直接传入 token（不推荐，会进入命令历史）")
    p.add_argument("--token-env", default="GH_TOKEN", help="从该环境变量读取 token（默认 GH_TOKEN）")
    p.add_argument("--save", action="store_true", help="持久化到用户环境变量")
    p.add_argument("--push", action="store_true", help="校验后立即推送仓库")
    p.add_argument("--repo", default=DEFAULT_REPO, help=f"仓库名（默认 {DEFAULT_REPO}）")
    p.add_argument("--private", action="store_true", help="推送为私有仓库（默认公开）")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    token = (args.token or os.environ.get(args.token_env, "")).strip()
    if not token:
        try:
            token = getpass.getpass("粘贴 GitHub PAT（输入不回显）: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。", file=sys.stderr)
            return 1
    if not token:
        print("未提供 token，退出。", file=sys.stderr)
        return 1

    print(f"待校验 token: {mask(token)}")
    try:
        login, scopes = validate(token)
        print(f"✓ 身份校验通过: {login}")
        print(f"  scope: {scopes or '(fine-grained，未返回 scope 头)'}")
        warns = check_scopes(scopes)
        warns += check_repo_access(login, args.repo, token)
    except RuntimeError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2

    for w in warns:
        print(f"⚠ {w}")

    if args.save:
        try:
            persist(token)
        except RuntimeError as e:
            print(f"✗ 持久化失败：{e}", file=sys.stderr)
            return 3

    if args.push:
        return run_push(token, args.repo, not args.private)

    if not args.save:
        print("\n未持久化。可选方式：")
        print("  PowerShell（当前会话） : $env:GH_TOKEN = '<token>'")
        print("  PowerShell（永久）     : setx GH_TOKEN \"<token>\"")
        print("  bash/zsh               : export GH_TOKEN='<token>'")
        print("  或重新运行本脚本并加 --save --push")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
