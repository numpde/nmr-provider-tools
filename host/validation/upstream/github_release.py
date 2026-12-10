"""Admit GitHub release observations before publication or asset acquisition."""

import json
from pathlib import Path
import reprlib
import sys


def database_id(github_database_id: object) -> int:
    """Require the positive integer identity used by GitHub's REST resources."""

    if not ((type(github_database_id) is int) and (github_database_id > 0)):
        raise ValueError(f"Cannot identify a GitHub resource: {reprlib.repr(github_database_id)=} must be a positive integer")

    return github_database_id


def lookup(*, command_status: str, response_path: str) -> str:
    """Distinguish explicit absence from lookup failure, including draft releases."""

    if command_status != "0":
        return "unknown"

    try:
        document = json.loads(Path(response_path).read_text())
    except json.JSONDecodeError:
        return "unknown"

    match document:
        case {"errors": errors} if errors:
            return "unknown"
        case {"data": {"repository": {"release": None}}}:
            return "absent"
        case {"data": {"repository": {"release": dict()}}}:
            return "exists"
        case _:
            return "unknown"


def draft_id(document: object, tag: str) -> int:
    """Identify the intended draft without using the published-tag endpoint."""

    match document:
        case {
            "data": {"repository": {"release": {"databaseId": identity, "tagName": observed_tag, "isDraft": True}}}
        } if observed_tag == tag:
            return database_id(identity)
        case _:
            raise ValueError(f"Cannot identify the GitHub draft for {tag=}; retain the draft and captured response")


def release(document: object, *, release_id: int, tag: str, draft: bool) -> dict[str, object]:
    """Check that an ID-addressed observation still names the intended release."""

    if not (
        isinstance(document, dict) and
        (database_id(document.get("id")) == release_id) and
        (document.get("tag_name") == tag) and
        (document.get("draft") is draft)
    ):
        raise ValueError(f"Cannot confirm GitHub release {release_id=}, {tag=}, {draft=}; inspect the captured response")

    return document


def assets(
    document: object,
    *,
    release_id: int,
    tag: str,
    title: str,
    notes: Path,
    names: list[str],
    complete: bool = True
) -> list[tuple[int, str]]:
    """Admit authored draft metadata and its closed uploaded asset roster."""
    draft = release(document, release_id=release_id, tag=tag, draft=True)

    if not ((draft.get("name") == title) and (draft.get("body") == notes.read_text())):
        raise ValueError(f"Cannot admit GitHub draft {release_id=}, {tag=}: title and notes must match the qualified release")

    observed = draft.get("assets")

    if not (isinstance(observed, list) and ((not complete) or (len(observed) == len(names)))):
        raise ValueError(f"Cannot acquire GitHub draft {release_id=}: uploaded roster must match {names=}")

    identities: dict[str, int] = {}

    for asset in observed:
        match asset:
            case {"id": identity, "name": str(name), "state": "uploaded"} if (
                (name in names) and
                (
                    name not in identities
                )
            ):
                identities[name] = database_id(identity)
            case _:
                raise ValueError(f"Cannot acquire GitHub draft {release_id=}: each expected asset must be uploaded exactly once")

    return [(identities[name], name) for name in names if name in identities]


def main() -> None:
    """Project one captured response for the shell publication owner."""

    match sys.argv[1:]:
        case ["lookup", command_status, response_path]:
            print(lookup(command_status=command_status, response_path=response_path))
        case ["draft-id", tag, response_path]:
            print(draft_id(json.loads(Path(response_path).read_text()), tag))
        case [mode, release_id, tag, title, notes, response_path, *names] if mode in ("assets", "resumable-assets"):
            for (identity, name) in assets(
                json.loads(Path(response_path).read_text()),
                release_id=int(release_id),
                tag=tag,
                title=title,
                notes=Path(notes),
                names=names,
                complete=(mode == "assets"),
            ):
                print(f"{identity}\t{name}")
        case ["published", release_id, tag, response_path]:
            release(json.loads(Path(response_path).read_text()), release_id=int(release_id), tag=tag, draft=False)
        case _:
            raise SystemExit("Supply lookup STATUS RESPONSE, draft-id TAG RESPONSE, assets ID TAG TITLE NOTES RESPONSE NAMES..., resumable-assets ID TAG TITLE NOTES RESPONSE NAMES..., or published ID TAG RESPONSE")


if __name__ == "__main__":
    main()
