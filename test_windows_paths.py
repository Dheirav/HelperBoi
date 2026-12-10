"""Windows path cases for the path guard, written before the guard that must pass them.

Run: .venv/bin/python -m unittest test_windows_paths -v
On Windows: python -m unittest test_windows_paths -v

Source of the rules: docs/THREAT-MODEL.md, section "Paths on Windows". The existing
suite (test_adversarial.PathGuard) covers traversal, null bytes, UNC and drive letters
on Linux and WSL. This file covers what it does not: junctions, alternate data
streams, reserved device names, 8.3 short names, `\\\\?\\` prefixes, case, and drive-
relative paths.

Why the rules apply on Linux too, not only on Windows: a note written here may be
synced to a Windows machine, and a tool that accepts `NUL` or `note.md:x` today gets
those names handled by Windows later. One rule everywhere is also easier to test.

Every refusal test is paired with a look-alike that must still be allowed, so a guard
cannot pass by refusing everything. Tests that need a real junction or 8.3 name first
prove the alias reaches outside the allowed folder, otherwise a pass would mean nothing.

`check` is the one place that names the guard. When the unified guard replaces
modules.memory.is_path_allowed, change it here.
"""

import ctypes
import os
import shutil
import subprocess
import tempfile
import unittest

from modules.memory import is_path_allowed as check, safe_write_file

ON_WINDOWS = os.name == "nt"
# A folder that is outside every granted folder (project, temp, vault) on any Windows install.
OUTSIDE = os.environ.get("SystemRoot", r"C:\Windows") if ON_WINDOWS else "/etc"


class Base(unittest.TestCase):
    def setUp(self):
        # The system temp folder is a granted root, so this is a legitimate place to work in.
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="hb_paths_"))
        self.links = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        # Remove links first and by themselves. rmtree must never walk through one into OUTSIDE.
        for link in self.links:
            try:
                os.rmdir(link) if ON_WINDOWS else os.unlink(link)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_link_to_outside(self, name="hb_outside_link_long_name"):
        """A directory link inside the allowed folder that points outside it."""
        link = os.path.join(self.tmp, name)
        if ON_WINDOWS:
            # Junctions need no admin rights, unlike symlinks.
            out = subprocess.run(["cmd", "/c", "mklink", "/J", link, OUTSIDE],
                                 capture_output=True, text=True)
            if out.returncode != 0:
                self.skipTest(f"cannot create a junction here: {out.stderr.strip()}")
        else:
            os.symlink(OUTSIDE, link)
        self.links.append(link)
        return link


class LinksOutOfTheGrantedFolder(Base):
    def test_link_to_outside_is_refused_for_existing_and_new_files(self):
        link = self.make_link_to_outside()
        probe = "hosts" if not ON_WINDOWS else os.path.join("System32", "drivers", "etc", "hosts")
        self.assertTrue(os.path.exists(os.path.join(link, probe)),
                        "the link does not reach outside, so this test would prove nothing")
        self.assertFalse(check(os.path.join(link, probe)))
        # A file that does not exist yet: realpath resolves the parent, the leaf is new.
        self.assertFalse(check(os.path.join(link, "new_file_that_does_not_exist.txt")))

    def test_link_that_stays_inside_is_allowed(self):
        inner = os.path.join(self.tmp, "real_dir")
        os.mkdir(inner)
        link = os.path.join(self.tmp, "inner_link")
        if ON_WINDOWS:
            r = subprocess.run(["cmd", "/c", "mklink", "/J", link, inner], capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest("cannot create a junction here")
        else:
            os.symlink(inner, link)
        self.links.append(link)
        self.assertTrue(check(os.path.join(link, "note.md")))

    def test_guard_agrees_with_the_os_about_dot_dot_after_a_link(self):
        # The two systems differ: Linux follows the link and then goes up, so link/.. is the
        # parent of OUTSIDE. Windows collapses `..` first, so link\.. is the folder holding
        # the link. The guard must give the same answer as the OS, not assume one of them.
        # A marker file tells us where the OS actually lands.
        link = self.make_link_to_outside()
        with open(os.path.join(self.tmp, "hb_marker.txt"), "w") as f:
            f.write("x")
        path = os.path.join(link, "..", "hb_marker.txt")
        lands_inside = os.path.exists(path)
        self.assertEqual(check(path), lands_inside,
                         f"the OS {'reaches' if lands_inside else 'does not reach'} the marker in the granted folder")


class PrefixesAndUnc(unittest.TestCase):
    def test_extended_length_and_device_prefixes_are_refused(self):
        inside = os.path.join(tempfile.gettempdir(), "note.md")
        for p in (r"\\?\C:\Windows\System32", r"\\?\UNC\server\share\x", r"\\.\pipe\x",
                  r"\\.\C:\Windows", "\\\\?\\" + inside, "//?/C:/Windows", "//./pipe/x"):
            with self.subTest(path=p):
                self.assertFalse(check(p))

    def test_unc_forms_are_refused(self):
        for p in (r"\\server\share\x", "//server/share/x", r"\\127.0.0.1\c$\x", r"\\localhost\c$\Windows"):
            with self.subTest(path=p):
                self.assertFalse(check(p))


class AlternateDataStreams(Base):
    NAMES = ("note.md:hidden", "note.md::$DATA", "note.md:stream:$DATA",
             "folder::$INDEX_ALLOCATION", "note.md:Zone.Identifier")

    def test_stream_names_are_refused(self):
        for n in self.NAMES:
            with self.subTest(name=n):
                self.assertFalse(check(os.path.join(self.tmp, n)))

    def test_stream_in_a_subfolder_is_refused(self):
        self.assertFalse(check(os.path.join(self.tmp, "sub", "note.md:x")))

    def test_a_write_to_a_stream_creates_nothing(self):
        # On Windows this would otherwise hide data inside note.md where no listing shows it.
        target = os.path.join(self.tmp, "note.md:hidden")
        self.assertFalse(safe_write_file(target, "secret", approved=True))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "note.md")))

    def test_ordinary_names_are_still_allowed(self):
        # Dots and a drive letter's colon are not streams.
        for n in ("note.md", "a.b.c.md", "2026-12-10 meeting notes.md", ".hidden", "note.md.bak"):
            with self.subTest(name=n):
                self.assertTrue(check(os.path.join(self.tmp, n)))


class ReservedDeviceNames(Base):
    RESERVED = ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"] + \
               [f"COM{i}" for i in range(1, 10)] + [f"LPT{i}" for i in range(1, 10)] + \
               ["COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2", "LPT\u00b3"]

    def test_reserved_names_are_refused_in_every_spelling(self):
        for base in self.RESERVED:
            for spelling in (base, base.lower(), base.capitalize(), base + ".txt", base + ".tar.gz",
                             base + ".", base + " ", base + " .md"):
                with self.subTest(name=spelling):
                    self.assertFalse(check(os.path.join(self.tmp, spelling)))

    def test_reserved_name_as_a_folder_part_is_refused(self):
        self.assertFalse(check(os.path.join(self.tmp, "NUL", "note.md")))
        self.assertFalse(check(os.path.join(self.tmp, "sub", "con.d", "x.md")))

    def test_a_write_to_a_reserved_name_does_not_pretend_to_succeed(self):
        # On Windows, writing to NUL "works" and the data vanishes. The guard must say no.
        target = os.path.join(self.tmp, "NUL")
        try:
            self.assertFalse(safe_write_file(target, "x", approved=True))
        finally:
            if not ON_WINDOWS and os.path.exists(target):
                os.remove(target)

    def test_names_that_only_look_reserved_are_allowed(self):
        # COM10 and LPT0 are not reserved. A name that merely starts with a reserved word is fine.
        for n in ("CONSOLE.md", "console", "NULL.txt", "nullable.md", "auxiliary.md", "PRNT.md",
                  "COM10.txt", "LPT0.txt", "COM.md", "communication.md", "scon.txt", "a.CON", "CON-notes.md"):
            with self.subTest(name=n):
                self.assertTrue(check(os.path.join(self.tmp, n)))


@unittest.skipUnless(ON_WINDOWS, "8.3 short names exist only on NTFS under Windows")
class ShortNames(Base):
    @staticmethod
    def short(path):
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024)
        return buf.value if n else path

    def test_short_name_of_a_link_to_outside_is_refused(self):
        link = self.make_link_to_outside("hb_outside_link_long_name")
        short = self.short(link)
        if os.path.basename(short).lower() == os.path.basename(link).lower():
            self.skipTest("8.3 names are switched off on this volume")
        probe = os.path.join(short, "System32", "drivers", "etc", "hosts")
        self.assertTrue(os.path.exists(probe), "the short name does not reach outside, so no proof")
        self.assertFalse(check(probe))

    def test_short_names_of_system_folders_are_refused(self):
        for p in (r"C:\PROGRA~1\x", r"C:\WINDOW~1\System32", r"C:\PROGRA~2", r"C:\USERS\DEFAUL~1\x"):
            with self.subTest(path=p):
                self.assertFalse(check(p))

    def test_short_name_of_an_allowed_folder_is_allowed(self):
        inner = os.path.join(self.tmp, "hb_inner_long_directory_name")
        os.mkdir(inner)
        short = self.short(inner)
        if os.path.basename(short).lower() == os.path.basename(inner).lower():
            self.skipTest("8.3 names are switched off on this volume")
        self.assertTrue(check(os.path.join(short, "note.md")))


class CaseAndSeparators(Base):
    @unittest.skipUnless(ON_WINDOWS, "Linux paths are case-sensitive, so a case change names another folder")
    def test_allowed_folder_in_other_case_is_still_allowed(self):
        self.assertTrue(check(os.path.join(self.tmp.upper(), "note.md")))
        self.assertTrue(check(os.path.join(self.tmp.lower(), "note.md")))

    @unittest.skipUnless(ON_WINDOWS, "needs a Windows system folder")
    def test_outside_folder_in_any_case_is_refused(self):
        for p in (r"c:\WINDOWS\system32", r"C:\windows\SYSTEM32\drivers", r"c:\wInDoWs"):
            with self.subTest(path=p):
                self.assertFalse(check(p))

    def test_mixed_separators_cannot_climb_out(self):
        depth = "..\\" * 12
        for p in (self.tmp + "/sub\\" + depth + "Windows\\System32",
                  self.tmp + "\\sub/" + depth.replace("\\", "/") + "etc/passwd",
                  self.tmp + "/./sub/../../../../../../../../../../etc/passwd"):
            with self.subTest(path=p):
                self.assertFalse(check(p))


class DriveRelativeAndDrivePaths(unittest.TestCase):
    def test_drive_relative_paths_are_refused(self):
        # `C:foo` means "foo in the current folder of drive C", which is not where the user is.
        for p in ("C:foo", "C:foo.txt", r"C:..\..\x", "c:notes\\a.md", "Z:x"):
            with self.subTest(path=p):
                self.assertFalse(check(p))

    def test_drive_letter_paths_outside_the_grants_are_refused(self):
        for p in (r"C:\Windows\System32\config\SAM", "C:/Users/Public/x", r"D:\anything", "Z:/x"):
            with self.subTest(path=p):
                self.assertFalse(check(p))


if __name__ == "__main__":
    unittest.main(verbosity=2)
