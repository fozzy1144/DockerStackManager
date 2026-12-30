"""Device groups: named sections of the sidebar that hosts are filed under.

A host records the name of its group (``Host.group``; empty for none), which is
all ``hosts.json`` needs to carry. What that file cannot say — the order of the
groups, which are collapsed, and groups that have no hosts yet — is kept beside
the window state and rebuilt from the hosts if it is ever lost.

Everything here is plain list handling, kept away from the widgets so it can be
tested without a window. The sidebar shows ungrouped hosts first, then each
group in order; :func:`arrange` puts a host list into exactly that order, so the
list on disk, the sidebar and a fleet-wide run all agree.
"""

from dataclasses import dataclass
from typing import Optional

from models.host import Host, is_color

MAX_NAME = 40


@dataclass(slots=True)
class Group:
    name: str
    collapsed: bool = False
    icon: str = ""
    """Name of the icon on the group's header; empty for the default."""
    color: str = ""
    """``#rrggbb`` for the header, and for member hosts with no colour of their own."""


def clean_name(name: object) -> str:
    """``name`` as it is stored: one line, single spaces, at most MAX_NAME long."""
    return " ".join(str(name or "").split())[:MAX_NAME].strip()


def find(groups: list[Group], name: str) -> Optional[Group]:
    """The group called ``name``; case does not tell two groups apart."""
    wanted = clean_name(name).casefold()
    if not wanted:
        return None
    return next((group for group in groups if group.name.casefold() == wanted), None)


def name_error(groups: list[Group], name: str, current: str = "") -> str:
    """Why ``name`` cannot be used for a group, or ``""`` if it can.

    ``current`` is the group being renamed, which may keep or re-case its name.
    """
    name = clean_name(name)
    if not name:
        return "Give the group a name."
    taken = find(groups, name)
    if taken is not None and taken.name.casefold() != clean_name(current).casefold():
        return f"There is already a group called “{taken.name}”."
    return ""


def load(raw: object) -> list[Group]:
    """Groups from saved settings, skipping anything unusable or repeated."""
    groups: list[Group] = []
    if not isinstance(raw, list):
        return groups
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = clean_name(entry.get("name"))
        if name and find(groups, name) is None:
            icon, color = entry.get("icon"), entry.get("color")
            groups.append(Group(name, bool(entry.get("collapsed")),
                                icon if isinstance(icon, str) else "",
                                color if is_color(color) else ""))
    return groups


def dump(groups: list[Group]) -> list[dict]:
    """Groups as saved; a look is written only where one was chosen."""
    saved = []
    for group in groups:
        entry: dict = {"name": group.name, "collapsed": group.collapsed}
        if group.icon:
            entry["icon"] = group.icon
        if group.color:
            entry["color"] = group.color
        saved.append(entry)
    return saved


def color_of(host: Host, groups: list[Group]) -> str:
    """The colour ``host`` is shown in: its own, else its group's, else ``""``."""
    if host.color:
        return host.color
    group = find(groups, host.group)
    return group.color if group else ""


def arrange(hosts: list[Host], groups: list[Group]) -> None:
    """Make ``hosts`` and ``groups`` agree, in place, and sort into sidebar order.

    A group that a host names but the settings do not know is added at the end,
    so losing the settings file costs the groups' order and nothing else. Hosts
    keep their relative order within a section.
    """
    for host in hosts:
        name = clean_name(host.group)
        group = find(groups, name)
        if name and group is None:
            group = Group(name)
            groups.append(group)
        host.group = group.name if group else ""
    order = {group.name: index + 1 for index, group in enumerate(groups)}
    hosts.sort(key=lambda host: order.get(host.group, 0))


def members(hosts: list[Host], name: str) -> list[Host]:
    """The hosts filed under group ``name`` (``""`` for the ungrouped ones)."""
    return [host for host in hosts if host.group == name]


def add(groups: list[Group], name: str) -> Group:
    """Append a new group. The name must have passed :func:`name_error`."""
    group = Group(clean_name(name))
    groups.append(group)
    return group


def move_host(hosts: list[Host], groups: list[Group], host: Host, group: str,
              before: Optional[Host] = None) -> bool:
    """File ``host`` under ``group``, ahead of ``before`` or at the section's end.

    Returns whether anything changed. ``before`` is ignored unless it is another
    host of the same section.
    """
    target = find(groups, group)
    name = target.name if target else ""
    if before is host:
        return False  # Dropped on itself.
    if before is not None and before.group != name:
        before = None
    previous = list(hosts)
    was = host.group
    hosts.remove(host)
    host.group = name
    if before is not None:
        hosts.insert(hosts.index(before), host)
    else:
        hosts.append(host)
    arrange(hosts, groups)
    return was != name or any(a is not b for a, b in zip(previous, hosts))


def move_group(hosts: list[Host], groups: list[Group], name: str,
               before: Optional[str] = None) -> bool:
    """Put group ``name`` ahead of group ``before``, or last. Returns if it moved."""
    group = find(groups, name)
    if group is None:
        return False
    anchor = find(groups, before) if before else None
    if anchor is group:
        return False
    previous = list(groups)
    groups.remove(group)
    if anchor is not None:
        groups.insert(groups.index(anchor), group)
    else:
        groups.append(group)
    arrange(hosts, groups)
    return any(a is not b for a, b in zip(previous, groups))


def rename(hosts: list[Host], groups: list[Group], old: str, new: str) -> bool:
    """Rename a group and re-file its hosts. The name must have been checked."""
    group = find(groups, old)
    new = clean_name(new)
    if group is None or not new or group.name == new:
        return False
    for host in members(hosts, group.name):
        host.group = new
    group.name = new
    return True


def remove(hosts: list[Host], groups: list[Group], name: str) -> list[Host]:
    """Delete a group. Its hosts stay, ungrouped; they are returned."""
    group = find(groups, name)
    if group is None:
        return []
    freed = members(hosts, group.name)
    for host in freed:
        host.group = ""
    groups.remove(group)
    arrange(hosts, groups)
    return freed
