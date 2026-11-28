"""Security floors and exact source combinations drive the daily build."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import re

CI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CI))
import components
import go_security
import upstream_sync
from component_fixtures import inputs, files


def quickstart_upload(version='0.13.1', archive_hash='b' * 64, source=None,
                      origin=components.QUICKSTART_PREBUILT_ORIGIN):
    return (f"PKG_NAME:=quickstart\nPKG_VERSION:={version}\nPKG_RELEASE:=1\n"
            f"PKG_SOURCE:={source or components.QUICKSTART_SOURCE_NAME}\n"
            f"PKG_SOURCE_URL:={origin}\n"
            f"PKG_HASH:={archive_hash}\n"
            "define Package/$(PKG_NAME)\n"
            "\tDEPENDS:= +bash +e2fsprogs +parted \\\n"
            "\t\t+smartmontools +smartd +smartmontools-drivedb +mdadm +ip-full\n"
            "endef\n").encode()


class ComponentTests(unittest.TestCase):
    def run_prepare(self, recipe):
        import ca_security
        value = inputs()
        value['adguard'] = None
        value['quickstart']['files'] = files(recipe)
        value['fingerprint'] = components.fingerprint(value)
        name = tempfile.TemporaryDirectory()
        self.addCleanup(name.cleanup)
        root = Path(name.name)
        for path, rows in (('package/system/ca-certificates', value['ca']['files']),
                           ('feeds/custom_feed/quickstart', value['quickstart']['files'])):
            package = root / path
            package.mkdir(parents=True)
            components.write_package(package, rows)
        selected = root / 'components.json'
        selected.write_text(json.dumps(value))
        output = root / 'evidence/preparation.json'
        with patch('components.download', return_value=b'controlled archive'), \
                patch.object(ca_security, 'reproduce', return_value={'version': '20260816-r2'}):
            result = components.prepare(root, selected, output)
        return root, output, result

    def test_unreviewed_quickstart_bump_is_held_back_to_reviewed_bytes(self):
        pin = components.reviewed_quickstart_archive((0, 13, 1))
        root, output, result = self.run_prepare(quickstart_upload('0.13.1', 'f' * 64))
        prepared = (root / 'feeds/custom_feed/quickstart/Makefile').read_text()
        self.assertIn('PKG_VERSION:=' + pin['version'] + '\n', prepared)
        self.assertIn('PKG_HASH:=' + pin['source_archive_sha256'] + '\n', prepared)
        self.assertIn('PKG_SOURCE_URL:=' + components.QUICKSTART_PREBUILT_ORIGIN + '\n', prepared)
        state = json.loads(output.read_text())['quickstart']
        self.assertEqual(state['status'], 'reviewed-holdback')
        self.assertEqual(state['version'], pin['version'])
        self.assertEqual(state['upstream_version'], '0.13.1')
        self.assertEqual(state['upstream_source_archive_sha256'], 'f' * 64)
        self.assertEqual(state['security_exception_id'], pin['security_exception_id'])
        self.assertEqual(result['quickstart'], state)

    def test_reviewed_quickstart_archive_is_used_without_a_rewrite(self):
        pin = components.reviewed_quickstart_archive((0, 13, 1))
        recipe = quickstart_upload(pin['version'], pin['source_archive_sha256'])
        root, output, _ = self.run_prepare(recipe)
        prepared = (root / 'feeds/custom_feed/quickstart/Makefile').read_text()
        self.assertIn('PKG_VERSION:=' + pin['version'] + '\n', prepared)
        self.assertEqual(json.loads(output.read_text())['quickstart']['status'], 'upstream-reviewed')

    def test_quickstart_lock_below_every_reviewed_archive_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no reviewed QuickStart'):
            self.run_prepare(quickstart_upload('0.12.2'))

    def test_quickstart_pin_requires_the_exact_prebuilt_filename_and_origin(self):
        for recipe in (quickstart_upload('0.13.1', source='$(PKG_NAME)-$(PKG_VERSION).tar.gz'),
                       quickstart_upload('0.13.1', origin='https://example.com/prebuilt/')):
            with self.subTest(recipe=recipe):
                with self.assertRaises(ValueError):
                    self.run_prepare(recipe)

    def test_a_reviewed_patched_archive_needs_no_legacy_exception(self):
        policy = json.loads(components.SECURITY_POLICY.read_text())
        policy['reviewed_prebuilt_archives'].append({
            'version': '0.14.0',
            'source_archive_url': components.QUICKSTART_PREBUILT_ORIGIN + 'quickstart-binary-0.14.0.tar.gz',
            'source_archive_sha256': 'a' * 64,
            'security_exception_id': None,
            'reason': 'patched upstream rebuild reviewed'})
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'go-x509.json'
            path.write_text(json.dumps(policy))
            with patch.object(components, 'SECURITY_POLICY', path):
                rows = components.quickstart_reviewed_archives()
                self.assertEqual([row['version'] for row in rows], ['0.13.0', '0.14.0'])
                self.assertEqual(components.reviewed_quickstart_archive((0, 14, 0))['version'], '0.14.0')

    def test_reviewed_quickstart_archive_without_an_exact_exception_is_rejected(self):
        policy = json.loads(components.SECURITY_POLICY.read_text())
        policy['reviewed_prebuilt_archives'][0]['source_archive_sha256'] = 'f' * 64
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'go-x509.json'
            path.write_text(json.dumps(policy))
            with patch.object(components, 'SECURITY_POLICY', path), \
                    self.assertRaisesRegex(ValueError, 'exact security exception'):
                components.quickstart_reviewed_archives()

    def test_ca_archive_falls_back_when_debian_supersedes_the_pinned_upload(self):
        calls = []
        def download(url, limit=None):
            calls.append(url)
            if url.startswith('https://deb.debian.org/'):
                raise ValueError('curl: (22) 404')
            return b'reviewed bytes'
        with patch.object(components, 'download', download):
            self.assertEqual(components.fetch_ca_archive('20260816'), b'reviewed bytes')
        self.assertEqual(calls, [
            'https://deb.debian.org/debian/pool/main/c/ca-certificates/ca-certificates_20260816.tar.xz',
            'https://sources.openwrt.org/ca-certificates_20260816.tar.xz'])

    def test_ca_archive_still_fails_when_every_origin_is_missing(self):
        def download(url, limit=None):
            raise ValueError('curl: (22) 404')
        with patch.object(components, 'download', download), \
                self.assertRaisesRegex(ValueError, 'unavailable'):
            components.fetch_ca_archive('20260816')

    def test_quickstart_dependency_policy_is_exact_and_idempotent(self):
        recipe = ('PKG_VERSION:=0.13.0\n\tDEPENDS:= +bash +smartmontools-helper '
                  '+smartd +mdadm +smartmontools-drivedb\n'
                  '\t$(INSTALL_BIN) ./files/mdadm-helper $(1)/bin\n')
        expected = recipe.replace(' +mdadm', '').replace(' +smartmontools-drivedb', '')
        self.assertEqual(components.quickstart_recipe(recipe), expected)
        self.assertEqual(components.quickstart_recipe(expected), expected)
        for invalid in ('DEPENDS += +mdadm\n', 'DEPENDS:= +mdadm\nDEPENDS:= +bash\n',
                        'DEPENDS:= +mdadm \\\n'):
            with self.assertRaises(ValueError):
                components.quickstart_recipe(invalid)

    def test_field_accepts_upstream_subst_reassignment_and_still_rejects_rc(self):
        recipe = ("PKG_VERSION:=0.17.1-rc20261028\n"
                  "PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))\n")
        self.assertEqual(components.field(recipe, "PKG_VERSION"), "0.17.1-rc20261028")
        with self.assertRaisesRegex(ValueError, "stable three-part"):
            components.version(components.field(recipe, "PKG_VERSION"))

    def test_field_still_rejects_two_literal_versions_and_other_reassignments(self):
        for recipe in (
            "PKG_VERSION:=0.13.0\nPKG_VERSION:=0.13.1\n",
            "PKG_VERSION:=0.13.0\nPKG_VERSION:=0.14.0\n",
            "PKG_VERSION:=0.13.0\nPKG_VERSION:=$(PKG_VERSION)-r1\n",
            "PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))\nPKG_VERSION:=0.13.0\n",
            "PKG_VERSION:=0.13.0\nPKG_VERSION:=$(OTHER)\n",
        ):
            with self.subTest(recipe=recipe), self.assertRaisesRegex(ValueError, "missing/ambiguous"):
                components.field(recipe, "PKG_VERSION")

    def test_upstream_subst_reassignment_reaches_rc_rejection_in_prepare(self):
        recipe = quickstart_upload('0.17.1-rc20261028', 'f' * 64).decode()
        recipe = recipe.replace("PKG_VERSION:=0.17.1-rc20261028\n",
                                "PKG_VERSION:=0.17.1-rc20261028\n"
                                "PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))\n", 1)
        with self.assertRaisesRegex(ValueError, "stable three-part"):
            self.run_prepare(recipe.encode())

    def test_stable_version_with_subst_reassignment_still_prepares(self):
        recipe = quickstart_upload('0.13.1', 'f' * 64).decode()
        recipe = recipe.replace("PKG_VERSION:=0.13.1\n",
                                "PKG_VERSION:=0.13.1\n"
                                "PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))\n", 1)
        _, _, result = self.run_prepare(recipe.encode())
        self.assertEqual(result['quickstart']['status'], 'reviewed-holdback')
        self.assertEqual(result['quickstart']['upstream_version'], '0.13.1')

    def test_istoreos_upstream_recipe_is_pinned_to_linkease_reviewed_archive(self):
        # Upstream moved to istoreos in kenzok8/small-package bed39753, but the
        # reviewed 0.13.0 bytes only exist at the linkease prebuilt origin
        # (istoreos has no v0.13.0 release), so the pin must rewrite the fetch
        # location back to linkease or the pinned download would 404.
        recipe = quickstart_upload('0.13.1', 'f' * 64, origin=components.QUICKSTART_UPSTREAM_ORIGIN)
        root, _, result = self.run_prepare(recipe)
        prepared = (root / 'feeds/custom_feed/quickstart/Makefile').read_text()
        pin = components.reviewed_quickstart_archive((0, 13, 1))
        self.assertIn('PKG_VERSION:=' + pin['version'] + '\n', prepared)
        self.assertIn('PKG_HASH:=' + pin['source_archive_sha256'] + '\n', prepared)
        self.assertIn('PKG_SOURCE_URL:=' + components.QUICKSTART_PREBUILT_ORIGIN + '\n', prepared)
        self.assertNotIn(components.QUICKSTART_UPSTREAM_ORIGIN, prepared)
        self.assertEqual(result['quickstart']['status'], 'reviewed-holdback')
        self.assertEqual(result['quickstart']['upstream_version'], '0.13.1')

    def test_istoreos_rc_recipe_is_still_rejected_at_version(self):
        recipe = quickstart_upload('0.17.1-rc20261028', 'f' * 64,
                                   origin=components.QUICKSTART_UPSTREAM_ORIGIN).decode()
        recipe = recipe.replace("PKG_VERSION:=0.17.1-rc20261028\n",
                                "PKG_VERSION:=0.17.1-rc20261028\n"
                                "PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))\n", 1)
        with self.assertRaisesRegex(ValueError, "stable three-part"):
            self.run_prepare(recipe.encode())

    def test_reviewed_archive_entry_may_live_at_either_official_origin(self):
        policy = json.loads(components.SECURITY_POLICY.read_text())
        policy['reviewed_prebuilt_archives'].append({
            'version': '0.14.0',
            'source_archive_url': components.quickstart_archive_urls('0.14.0')[1],
            'source_archive_sha256': 'a' * 64,
            'security_exception_id': None,
            'reason': 'patched upstream rebuild reviewed'})
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'go-x509.json'
            path.write_text(json.dumps(policy))
            with patch.object(components, 'SECURITY_POLICY', path):
                rows = components.quickstart_reviewed_archives()
                self.assertEqual([row['version'] for row in rows], ['0.13.0', '0.14.0'])
                self.assertEqual(
                    components.reviewed_quickstart_archive((0, 14, 0))['source_archive_url'],
                    components.quickstart_archive_urls('0.14.0')[1])

    def test_omitted_adguard_does_not_resolve_or_download_a_release(self):
        value = inputs()
        releases = [{'stable': True, 'version': row['version'],
                     'files': [{'kind': 'source', 'filename': row['version'] + '.src.tar.gz',
                                'sha256': row['sha256']}]} for row in value['go']]
        def fetch(path):
            self.assertEqual(path, 'repos/' + components.CA_REPOSITORY + '/commits/master')
            return {'sha': value['ca']['commit']}
        with patch('components.plugin_sources.resolve', return_value=value['plugin_sources']), \
                patch('components.api', side_effect=fetch), \
                patch('components.package_files', side_effect=[value['ca']['files'], value['quickstart']['files']]), \
                patch('components.download', return_value=json.dumps(releases).encode()) as download:
            resolved = components.resolve()
        self.assertIsNone(resolved['adguard'])
        download.assert_called_once_with('https://go.dev/dl/?mode=json&include=all')

    def test_preparation_without_adguard_still_reproduces_ca(self):
        import ca_security
        value = inputs()
        value['adguard'] = None
        upstream_recipe = components.file_bytes(value['quickstart']['files'], 'Makefile')
        upstream_recipe += (b'define Package/$(PKG_NAME)\n'
                            b'\tDEPENDS:= +bash +e2fsprogs +parted \\\n'
                            b'\t\t+smartmontools +smartd +smartmontools-drivedb +mdadm +ip-full\n'
                            b'endef\n')
        value['quickstart']['files'] = files(upstream_recipe)
        value['fingerprint'] = components.fingerprint(value)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            for path, rows in (('package/system/ca-certificates', value['ca']['files']),
                               ('feeds/custom_feed/quickstart', value['quickstart']['files'])):
                package = root / path
                package.mkdir(parents=True)
                components.write_package(package, rows)
            selected = root / 'components.json'
            selected.write_text(json.dumps(value))
            output = root / 'evidence/preparation.json'
            ca = {'version': '20260816-r2'}
            with patch('components.download', return_value=b'controlled archive') as download, \
                    patch.object(ca_security, 'reproduce', return_value=ca) as reproduce:
                result = components.prepare(root, selected, output)
            reproduce.assert_called_once_with(root / 'package/system/ca-certificates', b'controlled archive')
            download.assert_called_once_with(
                'https://deb.debian.org/debian/pool/main/c/ca-certificates/ca-certificates_20260816.tar.xz')
            self.assertEqual(result['ca_version'], ca['version'])
            self.assertIsNone(json.loads(output.read_text())['adguard_version'])
            self.assertFalse((root / 'feeds/custom_feed/adguardhome').exists())
            # Resolving an upstream version must not undo the wrapper's
            # existing optional-storage dependency policy.
            prepared = (root / 'feeds/custom_feed/quickstart/Makefile').read_text()
            self.assertNotIn('+mdadm', prepared)
            self.assertNotIn('+smartmontools', prepared)
            self.assertNotIn('+e2fsprogs', prepared)
            self.assertNotIn('+parted', prepared)
            self.assertIn('+smartd', prepared)
            self.assertIn('+ip-full', prepared)

    def test_fixed_preparation_uses_verified_local_ca_archive_without_network(self):
        import ca_security
        value = inputs()
        archive = b"fixed CA archive bytes"
        archive_sha256 = hashlib.sha256(archive).hexdigest()
        archive_sha1 = hashlib.sha1(archive).hexdigest()
        recipe = components.file_bytes(value['ca']['files'], 'Makefile').decode()
        recipe = re.sub(r'(?m)^PKG_HASH:=.*$', 'PKG_HASH:=' + archive_sha256, recipe)
        recipe += '\nPKG_NAME:=ca-certificates\nPKG_SOURCE:=$(PKG_NAME)_$(PKG_VERSION).tar.xz\n'
        value['ca']['files'] = files(recipe.encode())
        quick_recipe = components.file_bytes(value['quickstart']['files'], 'Makefile')
        quick_recipe += b'\ndefine Package/$(PKG_NAME)\n\tDEPENDS:= +bash +ip-full\nendef\n'
        value['quickstart']['files'] = files(quick_recipe)
        value['adguard'] = None
        value['fingerprint'] = components.fingerprint(value)
        value = components.validate(value)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            component_path = root / 'components.json'
            component_path.write_text(json.dumps(value))
            archive_path = root / 'ca/ca-certificates.tar.xz'
            archive_path.parent.mkdir()
            archive_path.write_bytes(archive)
            quick = root / 'feeds/custom_feed/quickstart'
            ca = root / 'package/system/ca-certificates'
            for path, rows in ((quick, value['quickstart']['files']), (ca, value['ca']['files'])):
                path.mkdir(parents=True)
                components.write_package(path, rows)
            manifest_path = root / 'manifest.json'
            manifest_path.write_text(json.dumps({
                'schema_version': 2, 'source_run': '41031102553',
                'upstream_commit': '9f397975c7b47ce6986a6e39529d2f72fd5c729d',
                'artifact': {'id': '12978132447', 'sha256': '7' * 64},
                'components': {'path': 'components.json',
                               'sha256': hashlib.sha256(component_path.read_bytes()).hexdigest(),
                               'fingerprint': value['fingerprint']},
                'ca_archive': {'url': 'https://snapshot.debian.org/file/' + archive_sha1,
                               'path': 'ca/ca-certificates.tar.xz', 'sha256': archive_sha256},
                'http_inputs': [{'url': 'https://example.com/reviewed', 'path': 'payload',
                                 'sha256': hashlib.sha256(b'http payload').hexdigest()}],
            }))
            (root / 'payload').write_bytes(b'http payload')
            output = root / 'evidence/preparation.json'
            with patch('components.download', side_effect=AssertionError('network fetch in fixed mode')), \
                    patch.object(ca_security, 'reproduce', return_value={'version': '20260816-r2'}) as reproduce:
                result = components.prepare(root, component_path, output, fixed_manifest=manifest_path)
            reproduce.assert_called_once_with(ca, archive)
            self.assertEqual(result['ca_version'], '20260816-r2')
            self.assertEqual((root / 'dl/ca-certificates_20260816.tar.xz').read_bytes(), archive)

    def test_fixed_archive_staging_rejects_download_cache_symlink(self):
        with tempfile.TemporaryDirectory() as name, tempfile.TemporaryDirectory() as outside:
            root = Path(name)
            (root / 'dl').symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'cache symlink'):
                components.stage_download(root, 'ca-certificates_20260816.tar.xz', b'archive',
                                          hashlib.sha256(b'archive').hexdigest())
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_changed_security_or_plugin_input_has_a_new_identity(self):
        original = inputs()
        for change in (lambda v: v['go'][0].update(version='go1.26.11'),
                       lambda v: v['adguard'].update(version='0.107.80'),
                       lambda v: v['plugin_sources'][0].update(head_commit='f' * 40)):
            value = copy.deepcopy(original)
            change(value)
            self.assertNotEqual(components.fingerprint(value), original['fingerprint'])

    def test_history_and_unrelated_ca_repo_commits_do_not_rebuild(self):
        value = inputs()
        original = value['fingerprint']
        value['ca']['commit'] = 'f' * 40
        value['plugin_sources'][0]['previous_comparison'] = dict(value['plugin_sources'][0]['comparison'])
        value['fingerprint'] = components.fingerprint(value)
        self.assertEqual(value['fingerprint'], original)
        components.validate(value)

    def test_hash_tampering_or_version_regression_is_rejected(self):
        for mutate in (lambda v: v['go'][0].update(version='go1.26.9'),
                       lambda v: v['go'][1].update(version='go1.27.2'),
                       lambda v: v['adguard'].update(version='0.107.1'),
                       lambda v: v['ca']['files'][0].update(content='aW52YWxpZA==')):
            value = inputs()
            mutate(value)
            value['fingerprint'] = components.fingerprint(value)
            with self.assertRaises(ValueError):
                components.validate(value)

    def test_unsafe_source_paths_cannot_escape_prepared_package(self):
        for path in ('../Makefile', '/Makefile', './Makefile'):
            value = inputs()
            value['ca']['files'][0]['path'] = path
            value['fingerprint'] = components.fingerprint(value)
            with self.assertRaises(ValueError):
                components.validate(value)

    def resolution(self, value, state=None):
        return upstream_sync.resolve_head(upstream_sync.BASE_COMMIT, upstream_sync.BASE_COMMIT,
                                          'identical', upstream_sync.BASE_COMMIT, force=False,
                                          wrapper_commit='c' * 40, previous_state=state,
                                          component_inputs=value)

    def test_component_change_builds_once_without_a_main_source_update(self):
        value = inputs()
        self.assertTrue(self.resolution(value).should_build)
        with tempfile.TemporaryDirectory() as name:
            state = upstream_sync.write_state(Path(name) / 'state.json', wrapper_commit='c' * 40,
                                               upstream_commit=upstream_sync.BASE_COMMIT,
                                               build_started=True, outcome='failure', run_id='1', run_attempt='1',
                                               component_inputs=value)
            self.assertFalse(self.resolution(value, state).should_build)
            value['go'][0]['version'] = 'go1.26.11'
            value['fingerprint'] = components.fingerprint(value)
            self.assertTrue(self.resolution(value, state).should_build)

    def test_istore_openclash_and_docker_updates_each_trigger_one_build(self):
        value = inputs()
        with tempfile.TemporaryDirectory() as name:
            state = upstream_sync.write_state(Path(name) / 'state.json', wrapper_commit='c' * 40,
                                               upstream_commit=upstream_sync.BASE_COMMIT,
                                               build_started=True, outcome='success', run_id='1', run_attempt='1',
                                               component_inputs=value)
            for repo in ('linkease/istore', 'kenzok8/small-package', 'immortalwrt/packages',
                         'lisaac/luci-app-dockerman', 'lisaac/luci-lib-docker'):
                with self.subTest(repository=repo):
                    changed = copy.deepcopy(value)
                    row = next(r for r in changed['plugin_sources'] if r['repository'] == repo)
                    row['head_commit'] = 'f' * 40
                    row['comparison']['compare_status'] = 'ahead'
                    changed['fingerprint'] = components.fingerprint(changed)
                    self.assertTrue(self.resolution(changed, state).should_build)
                    attempt = Path(name) / (repo.replace('/', '-') + '.json')
                    attempted = upstream_sync.write_state(attempt, wrapper_commit='c' * 40,
                                                          upstream_commit=upstream_sync.BASE_COMMIT,
                                                          build_started=True, outcome='failure',
                                                          run_id='2', run_attempt='1', component_inputs=changed)
                    self.assertFalse(self.resolution(changed, attempted).should_build)

    def test_runtime_lock_and_component_bytes_are_both_bound(self):
        value = inputs()
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            lock, baseline, evidence = upstream_sync.prepare(CI / 'sources.lock.json', CI / 'baseline',
                                                             root / 'inputs', self.resolution(value), value)
            upstream_sync.verify_prepared(CI / 'sources.lock.json', CI / 'baseline', lock, baseline, evidence)
            value['go'][0]['version'] = 'go1.26.11'
            value['fingerprint'] = components.fingerprint(value)
            evidence.with_name('component-resolution.json').write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'component resolution differs'):
                upstream_sync.verify_prepared(CI / 'sources.lock.json', CI / 'baseline', lock, baseline, evidence)

    def test_newer_go_patch_updates_both_recipes_and_refuses_a_downgrade(self):
        import shutil
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            parent = root / 'feeds/packages/lang/golang'
            for series in ('1.26', '1.27'):
                dest = parent / ('golang' + series) / 'Makefile'
                dest.parent.mkdir(parents=True)
                shutil.copyfile(CI / 'tests/fixtures/go-security' / (series + '.mk'), dest)
            alias = parent / 'golang/Makefile'
            alias.parent.mkdir()
            shutil.copyfile(CI / 'tests/fixtures/go-security/default-alias.mk', alias)
            value = inputs()
            value['go'][0]['version'] = 'go1.26.11'
            value['go'][1]['version'] = 'go1.27.4'
            value['fingerprint'] = components.fingerprint(value)
            selected = root / 'components.json'
            selected.write_text(json.dumps(value))
            result = go_security.prepare(root, selected)
            self.assertEqual([row['version'] for row in result['recipes']], ['go1.26.11', 'go1.27.4'])
            before = {p: p.read_bytes() for p in parent.rglob('Makefile')}
            # Identical inputs are idempotent; a stale resolver cannot rewind
            # either compiler or partially write the other recipe.
            go_security.prepare(root, selected)
            value['go'][1]['version'] = 'go1.27.3'
            value['fingerprint'] = components.fingerprint(value)
            selected.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'refusing downgrade'):
                go_security.prepare(root, selected)
            self.assertEqual(before, {p: p.read_bytes() for p in parent.rglob('Makefile')})


if __name__ == '__main__':
    unittest.main()
