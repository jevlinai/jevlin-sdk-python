"""The environments under environments/ never ship: the sdist prunes the folder, and check_dist refuses any
environments/ path in the wheel or the sdist (the package job's real build runs with the folder present). CI still
compiles them and runs their standard-library tests."""
import pathlib
import tempfile
import unittest

from tests.test_check_dist import ROOT, check_dist, run, write_dist


class EnvironmentsExcludedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dist = pathlib.Path(self._tmp.name)

    def test_the_manifest_prunes_the_environments_folder(self) -> None:
        lines = (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
        self.assertIn("prune environments", lines)
        self.assertTrue((ROOT / "environments").is_dir())

    def test_an_environments_file_in_the_wheel_is_refused(self) -> None:
        write_dist(self.dist, wheel_extra={"environments/example_env/__init__.py": "x = 1\n"})
        refused = r"^wheel: environments/example_env/__init__\.py: an environments/ path"
        with self.assertRaisesRegex(check_dist.CheckError, refused):
            run(self.dist)

    def test_an_environments_file_in_the_sdist_is_refused(self) -> None:
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/environments/example_env/README.md": "# Example\n"})
        refused = r"^sdist: jevlin-0\.1\.0/environments/example_env/README\.md: an environments/ path"
        with self.assertRaisesRegex(check_dist.CheckError, refused):
            run(self.dist)

    def test_an_environments_folder_in_the_sdist_is_refused(self) -> None:
        top = "jevlin-0.1.0"
        dirs = (top, f"{top}/src", f"{top}/src/jevlin", f"{top}/src/jevlin.egg-info", f"{top}/environments")
        write_dist(self.dist, sdist_dirs=dirs)
        refused = r"^sdist: jevlin-0\.1\.0/environments: an environments/ path"
        with self.assertRaisesRegex(check_dist.CheckError, refused):
            run(self.dist)

    def test_only_a_folder_named_environments_is_refused_by_this_rule(self) -> None:
        for name, refused in (
            ("environments/x.py", True),
            ("jevlin-0.1.0/environments/", True),
            ("a/environments/b/c.json", True),
            ("jevlin/environments.py", False),
            ("jevlin/my_environments/x.py", False),
        ):
            with self.subTest(name=name):
                self.assertIs(check_dist._in_environments(name), refused)


class EnvironmentsInCITests(unittest.TestCase):
    def test_the_unit_tests_job_compiles_the_environments_and_runs_their_tests(self) -> None:
        # the environments' verifiers modules import nowhere in CI, so only the compile step sees a syntax error there
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("        run: python -m compileall -q src tests environments\n", text)
        env = "environments/jevlin_dated_search"
        self.assertIn(f"        run: python -B -m unittest discover -s {env}/tests -t {env}\n", text)


if __name__ == "__main__":
    unittest.main()
