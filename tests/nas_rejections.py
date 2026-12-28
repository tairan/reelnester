"""Pre-write rejection checks for the disposable SSH acceptance fixture."""

from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from reelnester import execution, pipeline
from reelnester.config import Settings
from reelnester.io import read, write
from reelnester.tree import require


def _reject(settings, expected, fingerprint=None):
    action = "apply" if fingerprint else "preflight"
    try:
        execution.run(action, settings, fingerprint=fingerprint)
    except ValueError as error:
        require(str(error) == expected, f"unexpected {action} rejection, expected {expected}")
    else:
        raise ValueError(f"{action} accepted an unsafe fixture")


def _cross_device(nas, settings):
    """Use the mount itself as a second media root so only staging crosses devices."""
    ready = nas.remote("""
        other = root.parent / "other"
        print(json.dumps(not any(other.iterdir()) and other.stat().st_dev != root.parent.stat().st_dev
                         and os.access(root.parent, os.W_OK | os.X_OK)))
    """)
    require(ready, "expected empty mount and writable staging parent on a different device")
    check = """
        other = root.parent / "other"
        item = other / "sample.txt"
        if create:
            with item.open("x") as f:
                f.write("test")
        st = item.stat()
        print(json.dumps([len(list(other.iterdir())), st.st_ino, st.st_mtime_ns, st.st_nlink, item.read_text()]))
    """
    original = nas.remote(check, create=True)
    try:
        with TemporaryDirectory() as state:
            other = Settings(
                Path(state), root=str(PurePosixPath(settings.root).parent / "other"), host=settings.host
            )
            preview = pipeline.run("all", other)
            require(
                preview["verification"]["ok"] and preview["stats"]["proposed_moves"] == 1,
                "invalid mount fixture",
            )
            _reject(other, "a writable same-volume staging parent is required")
            require(
                nas.remote(check, create=False) == original, "cross-device preflight changed the mount"
            )
    finally:
        nas.remote('(root.parent / "other" / "sample.txt").unlink()')


def reject_unsafe(nas, settings, proof):
    """Exercise the public execution boundary and restore the original preview."""
    before = nas.snapshot()
    status = execution.run("status", settings)
    path = settings.state / "plan.json"
    plan = read(path)
    require(settings.host and plan["plan_id"] == proof["plan_id"], "expected verified SSH preview")
    # The primary has another hard link. Replace a single-link video to vary only its inode.
    src = next(
        (
            p
            for p, e in plan["entries"].items()
            if p != e["target"] and e.get("media") and before[p][-1] == 1
        ),
        None,
    )
    require(src, "expected a single-link video move")
    dst = plan["entries"][src]["target"]
    pin = proof["fingerprint"]
    passed = []

    def reject(name, expected, tree=before, fingerprint=pin):
        _reject(settings, expected, fingerprint)
        require(nas.snapshot() == tree, f"{name} changed the media tree")
        passed.append(name)

    wrong = ("1" if pin[0] == "0" else "0") + pin[1:]
    reject("wrong-fingerprint", "wrong fingerprint", fingerprint=wrong)
    try:
        plan["entries"][src]["target"] = str(PurePosixPath(dst).with_stem("Replaced"))
        write(path, plan)
        reject("tampered-plan", "published plan differs from catalog")
    finally:
        plan["entries"][src]["target"] = dst
        write(path, plan)

    drift = "live verification failed, review the changes and regenerate the preview"
    saved = nas.remote(
        """
        import shutil, tempfile
        source = root / src
        saved = Path(tempfile.mkdtemp(dir=root.parent)) / "original"
        source.rename(saved)
        try:
            shutil.copy2(saved, source)
        except OSError:
            saved.replace(source)
            saved.parent.rmdir()
            raise
        print(json.dumps(str(saved)))
        """,
        src=src,
    )
    try:
        swapped = nas.snapshot()
        old, new = before[src], swapped[src]
        require(
            old[1] != new[1] and old[2:] == new[2:] and swapped == {**before, src: new},
            "expected only a new inode",
        )
        reject("replaced-source", drift, swapped)
        require(
            read(settings.state / "verification.json")["live"]["changed"] == [src], "wrong source drift"
        )
    finally:
        nas.remote("Path(saved).replace(root / src)\nPath(saved).parent.rmdir()", saved=saved, src=src)

    parents = [str(p) for p in PurePosixPath(dst).parents[:-1] if str(p) not in before]
    nas.remote(
        """
        target = root / dst
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as f:
            f.write(b"reserved")
        """,
        dst=dst,
    )
    try:
        occupied = nas.snapshot()
        reject("occupied-target", drift, occupied)
        require(
            read(settings.state / "verification.json")["live"]["added"] == sorted([dst, *parents]),
            "wrong target drift",
        )
    finally:
        nas.remote(
            "(root / dst).unlink()\nfor p in parents: (root / p).rmdir()", dst=dst, parents=parents
        )

    _cross_device(nas, settings)
    passed.append("cross-device-staging")
    parent = str(PurePosixPath(src).parent)
    mode, writable = nas.remote(
        """
        folder = root / parent
        mode = folder.stat().st_mode & 0o7777
        folder.chmod(mode & ~0o222)
        print(json.dumps([mode, os.access(folder, os.W_OK)]))
        """,
        parent=parent,
    )
    try:
        require(not writable, "test account bypasses write permissions")
        reject("not-writable", "not writable " + parent, fingerprint=None)
    finally:
        nas.remote("(root / parent).chmod(mode)", parent=parent, mode=mode)

    require(
        nas.snapshot() == before and execution.run("status", settings) == status,
        "rejection changed media or journal",
    )
    require(execution.run("preflight", settings) == proof, "original preview did not recover")
    return passed
