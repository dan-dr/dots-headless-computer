"""Choose one existing dot within the signed-in workspace. Discovery never changes access."""

import hashlib
import json
import re
import time

import connector
from connector import label, require

PRIMARY = "/tbo/primary"
LIST = "/tbo?limit=10&include_room_preview=false"


def identity(profile):
    require(isinstance(profile, dict), "Unexpected dot profile")
    slug = profile.get("id")
    require(isinstance(slug, str) and connector.SLUG.fullmatch(slug), "Unexpected dot ID")
    return slug


def personal(profile):
    flags = ("is_managed_dot", "is_workspace_admin_dot")
    return all(profile.get(k, False) is False for k in flags) and profile.get("created_by_me", True) is True


def primary_id(result):
    if result is None:
        return None
    choice = result.get("selection")
    require(
        isinstance(choice, dict) and type(choice.get("available")) is bool,
        "Unknown primary dot selection. Use the private link option.",
    )
    if not choice["available"]:
        return None
    profile = result.get("profile")
    dot = identity(profile)
    require(
        (choice.get("aeon_id") is None or choice["aeon_id"] == dot)
        and profile.get("is_primary", True) is True
        and profile.get("status", "active") == "active",
        "Primary dot selection changed. Inspect the active account first.",
    )
    return dot if personal(profile) else None


def candidates(api):
    """Use only the first catalog page. An incomplete page never identifies a sole dot."""
    preferred = api.request(PRIMARY, optional_listing=True)
    primary = primary_id(preferred)
    listing = api.request(LIST, optional_listing=True)
    if listing is None:
        return (primary, [preferred["profile"]]) if primary else (None, [])
    items = listing.get("items")
    require(isinstance(items, list) and len(items) <= 10, "Unknown dot list")
    ids = [identity(item) for item in items]
    require(len(set(ids)) == len(ids), "Duplicate dot identity. Inspect the workspace.")
    marked = [item["id"] for item in items if item.get("is_primary") is True and personal(item)]
    require(
        len(marked) <= 1 and (not primary or not marked or marked == [primary]),
        "Primary dot changed. No access granted.",
    )
    if listing.get("cursor") or listing.get("has_more") or listing.get("next_cursor"):
        return None, []
    if primary:
        require(primary in ids, "Primary dot missing from the list. Inspect the workspace.")
    active = [p for p in items if p.get("status") == "active"]
    if len(active) != 1 or not personal(active[0]):
        return None, active
    selected = active[0]
    if primary:
        require(
            primary == selected["id"] and selected.get("is_primary", True) is True,
            "Primary dot is not active. Inspect the workspace.",
        )
    if (preferred is None and selected.get("is_primary", True) is True) or primary == selected["id"]:
        return selected["id"], active
    return None, active


def select(api, *, private_link=False, interactive=True):
    """Return a verified target, asking only for missing information in a private TTY."""
    api.check_local_access()
    if private_link:
        require(interactive, "Private terminal required")
        dot, items = None, []
    else:
        dot, items = candidates(api)
    if not dot:
        require(interactive, "No unique personal dot. Use a private inspection.")
        if len(items) > 1:
            names = [label(p.get("display_name") or p.get("name")) for p in items]
            if len(set(n.casefold() for n in names)) == len(names):
                print("Choose the intended dot in this workspace.")
                for number, name in enumerate(names, 1):
                    print(f"{number}. {json.dumps(name, ensure_ascii=False)}")
                choice = input("Number, or Enter to use a private dot link: ").strip()
                if choice:
                    require(
                        re.fullmatch(r"[1-9][0-9]?", choice) and int(choice) <= len(items),
                        "Invalid choice. No grant sent.",
                    )
                    dot = items[int(choice) - 1]["id"]
        if not dot:
            print("Use the existing dot's ChatGPT link to choose it privately.")
            dot = connector.read_target()
    preview = next((p for p in items if p["id"] == dot), {})
    name = preview.get("display_name") or preview.get("name")
    actual, thread = connector.dot_profile(api, dot, name)
    require(preview.get("active_root_thread_id", thread) == thread, "Dot thread changed. Inspect again.")
    return dot, actual, thread


def receipt_path(config):
    return connector.state_directory(config["home"]) / "last-attachment.json"


def fingerprint(config, dot, thread):
    fields = [config["owner_hash"], config["environment_id"], dot, thread]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def remember(config, dot, thread):
    """Remember only a digest, so an agent can check the same target without its link."""
    path = receipt_path(config)
    require(not path.is_symlink(), "Unexpected verification record")
    connector.write_private_json(path, {"target": fingerprint(config, dot, thread), "at": int(time.time())})


def report(config):
    """Noninteractive readback. Never prompt for login, change a grant or return private names."""
    api = connector.API(config)
    require(connector.registry_status(api, config) == "connected", "Registry not connected")
    print("Registry connected.")
    path = receipt_path(config)
    require(
        path.is_file()
        and not path.is_symlink()
        and path.stat().st_size <= 256
        and not path.stat().st_mode & 0o077,
        "No private verification record yet.",
    )
    target = json.loads(path.read_text()).get("target")
    api.check_local_access()
    _, items = candidates(api)
    matches = []
    for item in items:
        thread = item.get("active_root_thread_id")
        if isinstance(thread, str) and fingerprint(config, item["id"], thread) == target:
            matches.append(item)
    if not matches and len(items) == 1 and not items[0].get("active_root_thread_id"):
        actual, thread = connector.dot_profile(api, items[0]["id"])
        if fingerprint(config, items[0]["id"], thread) == target:
            matches.append(dict(items[0], active_root_thread_id=thread, display_name=actual))
    require(len(matches) == 1, "Cannot rediscover the verified target. Use private inspection.")
    chosen = matches[0]
    name = chosen.get("display_name") or chosen.get("name")
    thread, _, _, row = connector.target_computers(api, config, chosen["id"], name)
    require(
        fingerprint(config, chosen["id"], thread) == target
        and row.get("status") == "connected"
        and row["is_attached"]
        and row.get("can_use_for_tasks") is True,
        "Task access could not be verified. Inspect privately.",
    )
    print("Verified the same dot, computer and task permission. A real task is a separate check.")


def inspect_or_grant(config, *, allow_change, private_link=False):
    api = connector.API(config)
    dot, name, selected = select(api, private_link=private_link)
    thread, _, _, row = connector.target_computers(api, config, dot, name)
    require(thread == selected, "Dot thread changed. Inspect again.")
    require(row.get("status") == "connected", "This computer is offline. Check service status.")
    server = label(config.get("label") or "this Linux computer")
    print("Computer " + json.dumps(server, ensure_ascii=False) + " is online.")
    print("Selected dot " + json.dumps(name, ensure_ascii=False) + ".")
    if row["is_attached"]:
        require(row.get("can_use_for_tasks") is True, "Attached but the dot cannot run tasks")
        print("Already attached. The backend reports permission to run tasks.")
    else:
        require(row.get("can_connect") is True, "Backend does not allow this grant")
        require(allow_change, "Online, but this dot has no grant. Run setup in a private terminal.")
        print("This dot can run commands as dots-run. It may read files, write where allowed")
        print("and reach network services. Data can return to ChatGPT. Decline if unsure.")
        require(
            input("Allow this dot to use this computer? [y/N] ").strip().lower() in ("y", "yes"),
            "Grant canceled. No attachment changed.",
        )
        connector.grant(api, config, dot, name, expected_thread=thread)
        print("Attachment verified. The backend reports permission to run tasks.")
    if allow_change:
        remember(config, dot, thread)
