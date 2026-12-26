"""Remote paths and file kinds, and the SSH client's file operations.

The path helpers are pure. The file operations are driven through an
``SSHClient`` whose SFTP channel and ``run`` are stand-ins, so nothing here
opens a socket.
"""

import stat
import unittest
from types import SimpleNamespace

import paramiko

from core import remote_files as rf
from core.remote_files import RemoteEntry
from core.ssh_client import CommandResult, SSHClient


class TestPaths(unittest.TestCase):
    def test_normalize_tidies_and_stays_inside_the_root(self):
        self.assertEqual(rf.normalize("/opt//media/./config/"), "/opt/media/config")
        self.assertEqual(rf.normalize("/opt/media/../../.."), "/")
        self.assertEqual(rf.normalize("  opt/x "), "/opt/x")
        self.assertEqual(rf.normalize(""), "/")

    def test_join_parent_and_basename(self):
        self.assertEqual(rf.join("/", "etc"), "/etc")
        self.assertEqual(rf.join("/opt/", "media"), "/opt/media")
        self.assertEqual(rf.parent("/opt/media"), "/opt")
        self.assertEqual(rf.parent("/opt"), "/")
        self.assertEqual(rf.parent("/"), "/")
        self.assertEqual(rf.basename("/opt/media/"), "media")
        self.assertEqual(rf.basename("/"), "/")

    def test_is_within_does_not_match_a_sibling_with_the_same_prefix(self):
        self.assertTrue(rf.is_within("/opt/media/x", "/opt/media"))
        self.assertTrue(rf.is_within("/opt/media", "/opt/media"))
        self.assertFalse(rf.is_within("/opt/media-old/x", "/opt/media"))
        self.assertTrue(rf.is_within("/anything", "/"))

    def test_rebase_follows_a_rename(self):
        self.assertEqual(rf.rebase("/opt/a/x.yml", "/opt/a", "/opt/b"), "/opt/b/x.yml")
        self.assertEqual(rf.rebase("/opt/a", "/opt/a", "/opt/b"), "/opt/b")
        self.assertEqual(rf.rebase("/opt/ab/x", "/opt/a", "/opt/b"), "/opt/ab/x")

    def test_name_error(self):
        self.assertEqual(rf.name_error("compose.yaml"), "")
        self.assertEqual(rf.name_error(".env"), "")
        for bad in ("", "   ", "a/b", "..", ".", "x" * 256):
            self.assertTrue(rf.name_error(bad), bad)


class TestEntries(unittest.TestCase):
    def test_folders_sort_first_and_dots_do_not_split_the_alphabet(self):
        names = [("zeta", True), ("alpha.txt", False), (".config", True),
                 ("Beta.txt", False), (".bashrc", False)]
        entries = [RemoteEntry(name, "/" + name, is_dir=is_dir) for name, is_dir in names]
        self.assertEqual([entry.name for entry in rf.sort_entries(entries)],
                         [".config", "zeta", "alpha.txt", ".bashrc", "Beta.txt"])

    def test_looks_binary(self):
        self.assertFalse(rf.looks_binary(b""))
        self.assertFalse(rf.looks_binary("services:\n  caf\u00e9: {}\n".encode()))
        self.assertTrue(rf.looks_binary(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"))
        self.assertTrue(rf.looks_binary(bytes(range(1, 32)) * 20 + b"\xff\xfe"))
        # Legacy 8-bit text is still text.
        self.assertFalse(rf.looks_binary("caf\u00e9 au lait\n".encode("latin-1") * 10))

    def test_a_sample_cut_mid_character_is_not_binary(self):
        text = ("\u00e9" * 5000).encode()  # 10,000 bytes: the 8192 cut splits nothing…
        self.assertFalse(rf.looks_binary(b"a" + text))  # …until shifted by one byte.

    def test_human_size(self):
        self.assertEqual(rf.human_size(0), "0 B")
        self.assertEqual(rf.human_size(812), "812 B")
        self.assertEqual(rf.human_size(4300), "4.2 KB")
        self.assertEqual(rf.human_size(5 * 1024 ** 3), "5.0 GB")
        self.assertEqual(rf.human_size(5000 * 1024 ** 3), "5000.0 GB")

    def test_file_kind(self):
        for name, kind in (
            ("compose.yaml", "yaml"), ("docker-compose.override.yml", "yaml"),
            ("Dockerfile", "docker"), ("Dockerfile.dev", "docker"),
            (".env", "env"), (".env.production", "env"), ("stack.env", "env"),
            ("backup.sh", "script"), ("nginx.conf", "config"), ("settings.json", "json"),
            ("logo.PNG", "image"), ("id_ed25519.pub", "key"), ("dump.tar.gz", "archive"),
            ("README", "file"), (".bashrc", "file"), ("notes.md", "text"),
        ):
            self.assertEqual(rf.file_kind(name), kind, name)


# ── SSH file operations ─────────────────────────────────────────────────────


def _attr(name, mode, size=0):
    return SimpleNamespace(filename=name, st_mode=mode, st_size=size, st_mtime=1700000000)


class FakeSFTP:
    """Just enough of ``paramiko.SFTPClient``: a dict of path -> bytes or None (dir)."""

    def __init__(self, files):
        self.files = files
        self.denied: set[str] = set()
        self.fail_next: list[Exception] = []

    def _check(self, path):
        if self.fail_next:
            raise self.fail_next.pop()
        if path in self.denied:
            raise PermissionError(13, "Permission denied")
        if path not in self.files:
            raise FileNotFoundError(2, "No such file")

    def normalize(self, _path):
        return "/home/deploy"

    def stat(self, path):
        self._check(path)
        content = self.files[path]
        if content is None:
            return _attr(path, stat.S_IFDIR | 0o755)
        return _attr(path, stat.S_IFREG | 0o644, len(content))

    def listdir_attr(self, path):
        self._check(path)
        found = []
        for full, content in self.files.items():
            if full != path and full.rpartition("/")[0] == path.rstrip("/"):
                name = full.rpartition("/")[2]
                if name.startswith("link"):
                    found.append(_attr(name, stat.S_IFLNK | 0o777))
                elif content is None:
                    found.append(_attr(name, stat.S_IFDIR | 0o755))
                else:
                    found.append(_attr(name, stat.S_IFREG | 0o644, len(content)))
        return found

    def file(self, path, _mode):
        self._check(path)
        content = self.files[path]
        return SimpleNamespace(__enter__=None, read=lambda n: content[:n])


class _Handle:
    def __init__(self, content):
        self._content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, count):
        return self._content[:count]


class FileSSH(SSHClient):
    """An SSHClient over a :class:`FakeSFTP`, with ``run`` replaying canned results."""

    def __init__(self, files=None, responses=None):
        super().__init__("host", "deploy")
        self.sftp = FakeSFTP(files or {})
        self.sftp.file = lambda path, _mode: (self.sftp._check(path),
                                              _Handle(self.sftp.files[path]))[1]
        self.opened = 0
        self._client = SimpleNamespace(open_sftp=self._open)
        self._responses = responses or {}
        self.commands: list[tuple[str, bool]] = []

    def _open(self):
        self.opened += 1
        return self.sftp

    def run(self, command, timeout=15, sudo=False, raw=False):
        self.commands.append((command, sudo))
        for (needle, as_root), result in self._responses.items():
            if needle in command and as_root == sudo:
                return result
        return CommandResult(exit_code=0)


FILES = {
    "/srv": None,
    "/srv/app": None,
    "/srv/app/compose.yaml": b"services: {}\n",
    "/srv/app/.env": b"TZ=UTC\n",
    "/srv/app/data": None,
    "/srv/app/link-to-data": b"",
    "/srv/app/link-broken": b"",
}


class TestListing(unittest.TestCase):
    def test_list_dir_sorts_and_resolves_links(self):
        ssh = FileSSH(dict(FILES))
        ssh.sftp.files["/srv/app/link-to-data"] = None  # stat() follows it to a folder
        del ssh.sftp.files["/srv/app/link-broken"]
        entries, error = ssh.list_dir("/srv/app")
        self.assertEqual(error, "")
        self.assertEqual([(e.name, e.is_dir, e.is_link) for e in entries], [
            ("data", True, False), ("link-to-data", True, True),
            ("compose.yaml", False, False), (".env", False, False),
        ])
        self.assertEqual(entries[2].path, "/srv/app/compose.yaml")
        self.assertEqual(entries[2].size, 13)

    def test_a_broken_link_is_listed_as_a_file(self):
        ssh = FileSSH(dict(FILES))
        real_stat = ssh.sftp.stat

        def stat_(path):
            if path.endswith("link-broken"):
                raise FileNotFoundError(2, "No such file")
            return real_stat(path)

        ssh.sftp.stat = stat_
        entries, _error = ssh.list_dir("/srv/app")
        broken = next(e for e in entries if e.name == "link-broken")
        self.assertTrue(broken.is_link)
        self.assertFalse(broken.is_dir)

    def test_errors_are_short_and_plain(self):
        ssh = FileSSH(dict(FILES))
        self.assertEqual(ssh.list_dir("/nope"), (None, "No such file or directory"))
        ssh.sftp.denied.add("/srv")
        self.assertEqual(ssh.list_dir("/srv"), (None, "Permission denied"))

    def test_not_connected(self):
        ssh = FileSSH()
        ssh._client = None
        self.assertEqual(ssh.list_dir("/"), (None, "Not connected."))
        self.assertEqual(ssh.make_dir("/x"), (False, "Not connected."))

    def test_one_channel_is_shared_and_reopened_when_stale(self):
        ssh = FileSSH(dict(FILES))
        ssh.list_dir("/srv")
        ssh.list_dir("/srv/app")
        self.assertEqual(ssh.opened, 1)
        ssh.sftp.fail_next.append(paramiko.SSHException("Channel closed"))
        entries, error = ssh.list_dir("/srv")
        self.assertEqual(error, "")
        self.assertEqual(len(entries), 1)
        self.assertEqual(ssh.opened, 2)

    def test_home_and_is_dir(self):
        ssh = FileSSH(dict(FILES))
        self.assertEqual(ssh.home_dir(), "/home/deploy")
        self.assertTrue(ssh.is_dir("/srv/app"))
        self.assertFalse(ssh.is_dir("/srv/app/.env"))
        self.assertFalse(ssh.is_dir("/missing"))


class TestReading(unittest.TestCase):
    def test_reads_over_sftp(self):
        ssh = FileSSH(dict(FILES))
        self.assertEqual(ssh.read_file("/srv/app/.env", 100), (b"TZ=UTC\n", ""))
        self.assertEqual(ssh.commands, [])

    def test_refuses_a_file_over_the_limit_without_fetching_it(self):
        ssh = FileSSH(dict(FILES))
        data, error = ssh.read_file("/srv/app/compose.yaml", 5)
        self.assertIsNone(data)
        self.assertTrue(error.startswith("too large"), error)
        self.assertEqual(ssh.commands, [])

    def test_falls_back_to_sudo_cat_when_sftp_may_not_read(self):
        ssh = FileSSH(dict(FILES), {
            ("cat", False): CommandResult(stderr="Permission denied", exit_code=1),
            ("cat", True): CommandResult(stdout="secret\n", exit_code=0),
        })
        ssh.sftp.denied.add("/srv/app/.env")
        self.assertEqual(ssh.read_file("/srv/app/.env", 100), (b"secret\n", ""))
        self.assertEqual([sudo for _command, sudo in ssh.commands], [False, True])
        self.assertIn("-le 100", ssh.commands[0][0])

    def test_reports_the_sftp_error_when_nothing_can_read_it(self):
        failed = CommandResult(stderr="nope", exit_code=1)
        ssh = FileSSH(dict(FILES), {("cat", False): failed, ("cat", True): failed})
        self.assertEqual(ssh.read_file("/missing", 100), (None, "No such file or directory"))


class TestChanging(unittest.TestCase):
    def test_commands_quote_their_paths(self):
        ssh = FileSSH()
        self.assertEqual(ssh.make_dir("/srv/my dir"), (True, ""))
        self.assertEqual(ssh.commands[-1][0], "mkdir -- '/srv/my dir'")
        ssh.rename("/srv/a b", "/srv/c; rm -rf x")
        self.assertEqual(ssh.commands[-1][0],
                         "test ! -e '/srv/c; rm -rf x' && mv -- '/srv/a b' '/srv/c; rm -rf x'")
        ssh.create_file("/srv/it's")
        self.assertIn("""'/srv/it'"'"'s'""", ssh.commands[-1][0])

    def test_retries_as_root_only_when_permission_was_the_problem(self):
        ssh = FileSSH(responses={
            ("mkdir", False): CommandResult(
                stderr="mkdir: cannot create directory '/opt/x': Permission denied", exit_code=1),
            ("mkdir", True): CommandResult(exit_code=0),
        })
        self.assertEqual(ssh.make_dir("/opt/x"), (True, ""))
        self.assertEqual([sudo for _c, sudo in ssh.commands], [False, True])

        ssh = FileSSH(responses={
            ("mkdir", False): CommandResult(stderr="mkdir: File exists\nmore", exit_code=1)})
        self.assertEqual(ssh.make_dir("/opt/x"), (False, "mkdir: File exists"))
        self.assertEqual(len(ssh.commands), 1)

    def test_create_and_rename_explain_a_clash(self):
        clash = CommandResult(exit_code=1)
        ssh = FileSSH(responses={("test ! -e", False): clash})
        self.assertEqual(ssh.create_file("/srv/a.txt"), (False, "a.txt already exists."))
        self.assertEqual(ssh.rename("/srv/a", "/srv/b"), (False, "b already exists."))

    def test_remove_refuses_the_root_and_system_directories(self):
        ssh = FileSSH()
        for path in ("/", "/etc", "/home/", "/usr/../var", "//opt"):
            ok, error = ssh.remove(path)
            self.assertFalse(ok, path)
            self.assertIn("Refusing", error)
        self.assertEqual(ssh.commands, [])
        self.assertEqual(ssh.remove("/opt/old stack"), (True, ""))
        self.assertEqual(ssh.commands[-1][0], "rm -rf -- '/opt/old stack'")

    def test_transfers_report_failure(self):
        ssh = FileSSH()
        ssh.sftp.get = lambda remote, local: None
        self.assertEqual(ssh.download("/srv/a", "a"), (True, ""))

        def refuse(_local, _remote):
            raise PermissionError(13, "Permission denied")

        ssh.sftp.put = refuse
        self.assertEqual(ssh.upload("a", "/etc/a"), (False, "Permission denied"))


class TestShell(unittest.TestCase):
    def test_open_shell_asks_for_an_xterm_of_the_given_size(self):
        asked = {}
        channel = SimpleNamespace(settimeout=lambda value: asked.update(timeout=value))

        def invoke_shell(**options):
            asked.update(options)
            return channel

        ssh = SSHClient("host", "deploy")
        self.assertEqual(ssh.open_shell(), (None, "Not connected."))
        ssh._client = SimpleNamespace(invoke_shell=invoke_shell)
        self.assertEqual(ssh.open_shell(120, 40), (channel, ""))
        self.assertEqual(asked, {"term": "xterm-256color", "width": 120, "height": 40,
                                 "timeout": None})

    def test_open_shell_reports_a_refused_channel(self):
        def invoke_shell(**_options):
            raise paramiko.SSHException("Channel request denied")

        ssh = SSHClient("host", "deploy")
        ssh._client = SimpleNamespace(invoke_shell=invoke_shell)
        self.assertEqual(ssh.open_shell(), (None, "Channel request denied"))


if __name__ == "__main__":
    unittest.main()
