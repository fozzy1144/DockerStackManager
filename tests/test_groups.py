"""Device groups: the list handling behind the sidebar's sections.

Pure functions over hosts and groups — no window, no files.
"""

import unittest

from models import groups
from models.groups import Group
from models.host import Host


def _host(label: str, group: str = "") -> Host:
    return Host(hostname=f"{label}.example", username="deploy", label=label, group=group)


def _names(hosts: list[Host]) -> list[str]:
    return [host.label for host in hosts]


class TestNames(unittest.TestCase):
    def test_names_are_tidied(self):
        self.assertEqual(groups.clean_name("  Home \n  lab "), "Home lab")
        self.assertEqual(len(groups.clean_name("x" * 200)), groups.MAX_NAME)
        self.assertEqual(groups.clean_name(None), "")

    def test_a_blank_name_is_refused(self):
        self.assertTrue(groups.name_error([], "   "))

    def test_a_taken_name_is_refused_whatever_its_case(self):
        existing = [Group("Production")]
        self.assertIn("Production", groups.name_error(existing, "production"))
        self.assertEqual(groups.name_error(existing, "Staging"), "")

    def test_a_group_may_keep_or_recase_its_own_name(self):
        existing = [Group("Production"), Group("Staging")]
        self.assertEqual(groups.name_error(existing, "PRODUCTION", "Production"), "")
        self.assertTrue(groups.name_error(existing, "staging", "Production"))


class TestLoading(unittest.TestCase):
    def test_round_trip(self):
        saved = groups.dump([Group("A", True), Group("B")])
        self.assertEqual(groups.load(saved), [Group("A", True), Group("B")])

    def test_a_look_round_trips_and_is_written_only_where_chosen(self):
        saved = groups.dump([Group("A", icon="work", color="#6FA8FF"), Group("B")])
        self.assertEqual(saved[0], {"name": "A", "collapsed": False,
                                    "icon": "work", "color": "#6FA8FF"})
        self.assertEqual(saved[1], {"name": "B", "collapsed": False})
        self.assertEqual(groups.load(saved), [Group("A", False, "work", "#6FA8FF"), Group("B")])

    def test_an_unusable_look_is_dropped_and_the_group_kept(self):
        for bad in ("blue", "#12345", "#GGGGGG", 7, None):
            loaded = groups.load([{"name": "A", "color": bad, "icon": 3}])
            self.assertEqual(loaded, [Group("A")])

    def test_a_host_takes_its_groups_colour_unless_it_has_its_own(self):
        existing = [Group("Prod", color="#6FA8FF"), Group("Lab")]
        self.assertEqual(groups.color_of(_host("a", "Prod"), existing), "#6FA8FF")
        own = _host("b", "Prod")
        own.color = "#123456"
        self.assertEqual(groups.color_of(own, existing), "#123456")
        self.assertEqual(groups.color_of(_host("c", "Lab"), existing), "")
        self.assertEqual(groups.color_of(_host("d"), existing), "")
        self.assertEqual(groups.color_of(_host("e", "Gone"), existing), "")

    def test_unusable_settings_are_ignored(self):
        self.assertEqual(groups.load(None), [])
        self.assertEqual(groups.load({"name": "A"}), [])
        self.assertEqual(
            groups.load(["A", {}, {"name": " "}, {"name": "A"}, {"name": "a"}, {"name": 7}]),
            [Group("A"), Group("7")],
        )

    def test_host_round_trip_keeps_the_group(self):
        self.assertEqual(Host.from_dict(_host("a", "Lab").to_dict()).group, "Lab")

    def test_hosts_saved_before_groups_existed_are_ungrouped(self):
        self.assertEqual(Host.from_dict({"hostname": "h", "username": "u"}).group, "")
        self.assertEqual(Host.from_dict({"hostname": "h", "username": "u", "group": 3}).group, "")


class TestArrange(unittest.TestCase):
    def test_ungrouped_first_then_each_group_in_order(self):
        hosts = [_host("a", "Lab"), _host("b"), _host("c", "Prod"), _host("d", "Lab"), _host("e")]
        known = [Group("Prod"), Group("Lab")]
        groups.arrange(hosts, known)
        self.assertEqual(_names(hosts), ["b", "e", "c", "a", "d"])

    def test_a_group_only_a_host_knows_is_added_last(self):
        hosts = [_host("a", "Lab"), _host("b", "  prod ")]
        known = [Group("Prod", collapsed=True)]
        groups.arrange(hosts, known)
        self.assertEqual([group.name for group in known], ["Prod", "Lab"])
        self.assertEqual(hosts[0].group, "Prod")  # Filed under the group's own spelling.
        self.assertTrue(known[0].collapsed)

    def test_arranging_twice_changes_nothing(self):
        hosts = [_host("a", "Lab"), _host("b"), _host("c", "Lab")]
        known: list[Group] = []
        groups.arrange(hosts, known)
        first = _names(hosts)
        groups.arrange(hosts, known)
        self.assertEqual(_names(hosts), first)


class TestMoving(unittest.TestCase):
    def setUp(self):
        self.hosts = [_host("a"), _host("b"), _host("c", "Prod"), _host("d", "Prod"),
                      _host("e", "Lab")]
        self.groups = [Group("Prod"), Group("Lab"), Group("Empty")]
        self.a, self.b, self.c, self.d, self.e = self.hosts

    def test_into_a_group_goes_last(self):
        self.assertTrue(groups.move_host(self.hosts, self.groups, self.a, "Prod"))
        self.assertEqual(_names(self.hosts), ["b", "c", "d", "a", "e"])
        self.assertEqual(self.a.group, "Prod")

    def test_ahead_of_a_host_in_another_group(self):
        groups.move_host(self.hosts, self.groups, self.e, "Prod", self.d)
        self.assertEqual(_names(self.hosts), ["a", "b", "c", "e", "d"])
        self.assertEqual(self.e.group, "Prod")

    def test_reordering_within_a_section(self):
        self.assertTrue(groups.move_host(self.hosts, self.groups, self.b, "", self.a))
        self.assertEqual(_names(self.hosts), ["b", "a", "c", "d", "e"])

    def test_out_of_every_group(self):
        groups.move_host(self.hosts, self.groups, self.d, "")
        self.assertEqual(_names(self.hosts), ["a", "b", "d", "c", "e"])
        self.assertEqual(self.d.group, "")

    def test_into_an_empty_group(self):
        groups.move_host(self.hosts, self.groups, self.a, "empty")
        self.assertEqual(self.a.group, "Empty")
        self.assertEqual(_names(self.hosts), ["b", "c", "d", "e", "a"])

    def test_dropping_a_host_where_it_already_is_changes_nothing(self):
        self.assertFalse(groups.move_host(self.hosts, self.groups, self.a, "", self.b))
        self.assertFalse(groups.move_host(self.hosts, self.groups, self.d, "Prod"))
        self.assertFalse(groups.move_host(self.hosts, self.groups, self.c, "Prod", self.c))
        self.assertEqual(_names(self.hosts), ["a", "b", "c", "d", "e"])

    def test_an_unknown_group_means_no_group(self):
        groups.move_host(self.hosts, self.groups, self.c, "Nowhere")
        self.assertEqual(self.c.group, "")

    def test_a_group_moves_with_its_hosts(self):
        self.assertTrue(groups.move_group(self.hosts, self.groups, "Lab", "Prod"))
        self.assertEqual([group.name for group in self.groups], ["Lab", "Prod", "Empty"])
        self.assertEqual(_names(self.hosts), ["a", "b", "e", "c", "d"])

    def test_a_group_can_go_last(self):
        self.assertTrue(groups.move_group(self.hosts, self.groups, "Prod"))
        self.assertEqual([group.name for group in self.groups], ["Lab", "Empty", "Prod"])
        self.assertEqual(_names(self.hosts), ["a", "b", "e", "c", "d"])

    def test_a_group_dropped_where_it_is_does_not_move(self):
        self.assertFalse(groups.move_group(self.hosts, self.groups, "Prod", "Lab"))
        self.assertFalse(groups.move_group(self.hosts, self.groups, "Prod", "Prod"))
        self.assertFalse(groups.move_group(self.hosts, self.groups, "Empty"))
        self.assertFalse(groups.move_group(self.hosts, self.groups, "Missing", "Lab"))


class TestRenameAndRemove(unittest.TestCase):
    def setUp(self):
        self.hosts = [_host("a"), _host("b", "Prod"), _host("c", "Prod"), _host("d", "Lab")]
        self.groups = [Group("Prod"), Group("Lab")]

    def test_renaming_takes_the_hosts_along(self):
        self.assertTrue(groups.rename(self.hosts, self.groups, "prod", " Production "))
        self.assertEqual([group.name for group in self.groups], ["Production", "Lab"])
        self.assertEqual(_names(groups.members(self.hosts, "Production")), ["b", "c"])

    def test_renaming_to_the_same_name_is_nothing(self):
        self.assertFalse(groups.rename(self.hosts, self.groups, "Prod", "Prod"))
        self.assertFalse(groups.rename(self.hosts, self.groups, "Missing", "X"))

    def test_removing_a_group_keeps_its_hosts(self):
        freed = groups.remove(self.hosts, self.groups, "Prod")
        self.assertEqual(_names(freed), ["b", "c"])
        self.assertEqual([group.name for group in self.groups], ["Lab"])
        self.assertEqual(_names(self.hosts), ["a", "b", "c", "d"])
        self.assertEqual([host.group for host in self.hosts], ["", "", "", "Lab"])

    def test_adding_a_group(self):
        made = groups.add(self.groups, "  Edge  ")
        self.assertEqual(made, Group("Edge"))
        self.assertIs(self.groups[-1], made)


if __name__ == "__main__":
    unittest.main()
