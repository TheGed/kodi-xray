"""plain_files.py: the engine leaves only ordinary folders and single-link regular files.

Kodi profile backups (LibreELEC, CoreELEC and appliance OTA tools) refuse or mangle symlinks,
hard links, junctions and special files, so the downloaded engine must contain none of them.

  plain_files.py --fix <engine folder>   remove PyInstaller's library aliases, then check
  plain_files.py --archive <file.tar.gz> check every member of a built archive

PyInstaller 6 puts an alias _internal/<lib> -> <pkg>.libs/<lib> next to the libraries it
collects from a wheel's .libs folder. Every binary that needs one of them finds the real file
through its own $ORIGIN RPATH (av/_bundle, the FFmpeg libraries, numpy), so the aliases are
removed. Anything else that is not a plain file or folder fails the build.
"""
import os
import posixpath
import stat
import sys
import tarfile

REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
NAME_SURROGATE = 0x20000000  # reparse tags that point elsewhere: symlinks, junctions (not WOF)


def library_alias(name, linkname):
    """True for an alias <...>/_internal/<lib> -> <pkg>.libs/<lib> (posix separators)."""
    folder, lib = posixpath.split(name)
    parts = linkname.split("/")
    return (posixpath.basename(folder) == "_internal" and len(parts) == 2 and lib not in ("", ".", "..")
            and parts[0].endswith(".libs") and parts[0] != ".libs" and parts[1] == lib)


def redirect(info):
    """A link of any kind: a symlink, or on Windows a junction or other name surrogate."""
    if stat.S_ISLNK(info.st_mode):
        return True
    if not getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode) or bool(getattr(info, "st_reparse_tag", NAME_SURROGATE) & NAME_SURROGATE)


def problems(root):
    """Every path under root (root included) that is not an ordinary folder or a regular file
    with one link. Links are never followed."""
    found = []

    def plain(path, info):
        if redirect(info):
            return False
        if stat.S_ISDIR(info.st_mode):
            return True
        return stat.S_ISREG(info.st_mode) and info.st_nlink <= 1  # 0: Windows could not tell

    def walk(path):
        info = os.lstat(path)
        if not plain(path, info):
            found.append(path)
            return
        if stat.S_ISDIR(info.st_mode):
            for name in sorted(os.listdir(path)):
                walk(os.path.join(path, name))

    walk(root)
    return found


def fix(root):
    removed = []
    internal = os.path.join(root, "_internal")
    if os.path.isdir(internal) and not os.path.islink(internal):
        for name in sorted(os.listdir(internal)):
            path = os.path.join(internal, name)
            if not os.path.islink(path):
                continue
            target = os.readlink(path).replace(os.sep, "/")
            real = os.path.join(internal, *target.split("/"))
            folder = os.path.dirname(real)
            try:
                regular = stat.S_ISREG(os.lstat(real).st_mode)
            except OSError:
                regular = False  # a dangling alias: reported below
            if (library_alias("_internal/" + name, target) and not os.path.islink(folder)
                    and os.path.isdir(folder) and regular):
                os.unlink(path)
                removed.append(name)
    for name in removed:
        print("removed alias _internal/" + name)
    return problems(root)


def check_archive(path):
    """Plain members under xray-engine/ only, with names the add-on accepts."""
    bad, count = [], 0
    with tarfile.open(path) as archive:
        for member in archive:
            count += 1
            name = member.name
            if (not name or name.startswith("/") or "\\" in name or ":" in name
                    or ".." in name.split("/") or not (name == "xray-engine" or name.startswith("xray-engine/"))):
                bad.append("{} (unsafe name)".format(name))
            elif not (member.isfile() or member.isdir()):
                bad.append("{} ({})".format(name, "link" if member.issym() or member.islnk() else "special"))
    if not count:
        bad.append("{} (empty archive)".format(path))
    return bad


def main(argv):
    if len(argv) != 3 or argv[1] not in ("--fix", "--archive"):
        print(__doc__)
        return 2
    bad = fix(argv[2]) if argv[1] == "--fix" else check_archive(argv[2])
    for item in bad:
        print("not a plain file or folder:", item)
    if bad:
        return 1
    print("plain files only:", argv[2])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
