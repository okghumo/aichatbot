"""Publish an editable prompt (knowledge_base/whatsapp_persona/whatsapp_style) as the new live
version, straight from its file in git — that file IS what goes live, so git and the live database
can never drift apart as long as this is the only way a prompt gets changed by hand.

Usage (run wherever this process's DB_PATH points: a dev DB locally, the real one inside the
running backend container in production):

    python scripts/publish_prompt.py knowledge_base
    python scripts/publish_prompt.py knowledge_base --file /tmp/edited_kb.md   # a file not yet
                                                                                 # baked into this
                                                                                 # image
    python scripts/publish_prompt.py knowledge_base --by darsh --no-commit

After a successful push, if this process is running inside a git checkout (the stripped-down
Docker image isn't — it has no .git), the published file is committed and pushed automatically, so
`git log` on that file always shows exactly what went live and when. Pass --no-commit to skip that
(e.g. you already committed the file yourself).

In production, the running container has the repo checkout bind-mounted read-write at /repo (see
docker-compose.prod.yml) just so this can find a .git, and a deploy-key private key bind-mounted
so that push works. Use the /repo path there, not the image's own baked-in copy under data/, and
set PYTHONPATH=/app (this script's own directory isn't on sys.path otherwise):

    docker exec -e PYTHONPATH=/app <container> \
        python scripts/publish_prompt.py knowledge_base --file /repo/backend/data/knowledge_base.md
"""
import argparse
import subprocess
import sys
from pathlib import Path

from app import prompt_store


def _git_commit_and_push(file_path: Path, name: str, version: int) -> None:
    resolved = file_path.resolve()
    repo_root = next((p for p in resolved.parents if (p / ".git").exists()), None)
    if repo_root is None:
        print("(not inside a git checkout here, skipping commit - make sure this file is committed elsewhere)")
        return
    rel = resolved.relative_to(repo_root)
    status = subprocess.run(["git", "status", "--porcelain", str(rel)],
                             cwd=repo_root, capture_output=True, text=True, check=True).stdout
    if not status.strip():
        print(f"git: {rel} has no uncommitted changes, nothing to commit")
        return
    subprocess.run(["git", "add", str(rel)], cwd=repo_root, check=True)
    subprocess.run(["git", "commit", "-m", f"prompt: publish live {name} v{version}"], cwd=repo_root, check=True)
    subprocess.run(["git", "push"], cwd=repo_root, check=True)
    print(f"git: committed and pushed {rel}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", choices=prompt_store.EDITABLE)
    parser.add_argument("--file", help="content to publish (default: this repo's own data/<name>.md)")
    parser.add_argument("--by", default="admin", help="who is publishing (kept in the audit trail)")
    parser.add_argument("--reason", default="manual", help="short source label (kept in the audit trail)")
    parser.add_argument("--no-commit", action="store_true", help="skip the automatic git commit + push")
    args = parser.parse_args()

    path = Path(args.file) if args.file else prompt_store._file(args.name)  # pylint: disable=protected-access
    content = path.read_text(encoding="utf-8")
    try:
        version = prompt_store.apply(args.name, content, args.reason, args.by)
    except prompt_store.PromptChangeError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"{args.name} is now live at v{version}")

    if not args.no_commit:
        _git_commit_and_push(path, args.name, version)


if __name__ == "__main__":
    main()
