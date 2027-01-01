"""Tests for the upload, against an invented CloudKit in memory. Nothing here opens a connection."""
import base64
import contextlib
import hashlib
import http.client
import io
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

import publish
from publish import PublishError

SCHEMA = pathlib.Path(__file__).parents[1] / 'Directory.ckdb'


class FakeCloud(publish.Cloud):
    """Answers like CloudKit. `log` has what was changed in which order."""

    def __init__(self):
        self.stored, self.uploads, self.log = {}, {}, []
        #: When the index was written last, in seconds as `time.time` counts them.
        self.indexed = 0
        self.refused = self.lost = None

    def ask(self, subpath, body=None):
        """Answers without a connection."""
        return getattr(self, subpath.replace('/', '_'))(body)

    def users_caller(self, body):
        return {'userRecordName': '_me'}

    def described(self, name):
        user, data = self.stored[name]
        return {'recordName': name, 'created': {'userRecordName': user}, 'modified': {'timestamp': int(self.indexed * 1000)}, 'fields': {'data': {'value': {
            'size': len(data), 'downloadURL': f'https://cloud.example/{name}/${{f}}'}}}}

    def records_lookup(self, body):
        wanted = [record['recordName'] for record in body['records']]
        assert len(wanted) <= 200
        return {'records': [self.described(name) if name in self.stored else {'recordName': name, 'serverErrorCode': 'NOT_FOUND'}
                            for name in wanted]}

    def records_query(self, body):
        """Gives two records at a time."""
        start = int(body.get('continuationMarker', 0))
        found = [{key: value for key, value in self.described(name).items() if key != 'fields'} for name in sorted(self.stored)]
        return {'records': found[start:start + 2], **({'continuationMarker': str(start + 2)} if start + 2 < len(found) else {})}

    def assets_upload(self, body):
        return {'tokens': [{'url': f"https://cloud.example/upload/{body['tokens'][0]['recordName']}"}]}

    def records_modify(self, body):
        for operation in body['operations']:
            name = operation['record']['recordName']
            if name == self.refused:
                return {'records': [{'recordName': name, 'serverErrorCode': 'ACCESS_DENIED'}]}
            self.log.append((operation['operationType'], name))
            if operation['operationType'] == 'forceDelete':
                del self.stored[name]
            elif name != self.lost:
                self.indexed = time.time() if name == 'index' else self.indexed
                self.stored[name] = ('_me', self.uploads[operation['record']['fields']['data']['value']['receipt']])
        return {'records': []}

    def open(self, request, timeout):
        """Stands in for `urlopen`."""
        name = request.full_url.removeprefix('https://cloud.example/')
        if request.data is None:
            return io.BytesIO(self.stored[name.removesuffix('/data')][1])
        self.uploads[name] = request.data
        return io.BytesIO(json.dumps({'singleFile': {'receipt': name}}).encode())


class PublishTests(unittest.TestCase):
    """What is uploaded, in which order, and what leaves."""

    def setUp(self):
        """Makes an empty CloudKit with parts of four bytes."""
        self.cloud = FakeCloud()
        for patch in (unittest.mock.patch('urllib.request.urlopen', self.cloud.open), unittest.mock.patch.object(publish, 'PART_SIZE', 4)):
            patch.start()
            self.addCleanup(patch.stop)

    def publish(self, german, addresses=b'12'):
        """Publishes a catalog and a list of addresses. Returns the names of their parts and what was printed."""
        def entry(data):
            return {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        index = {'catalogs': [{'language': 'de', **entry(german)}], 'addresses': [{'digits': '0', **entry(addresses)}]}
        self.content = json.dumps(index).encode()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output:
            folder = pathlib.Path(folder)
            (folder / 'de.tsv.xz').write_bytes(german)
            (folder / 'addresses-0.bin').write_bytes(addresses)
            (folder / 'index.json').write_bytes(self.content)
            self.cloud.log.clear()
            publish.publish(self.cloud, folder)
        self.output = output.getvalue()
        return publish.names(index)

    def test_files_are_cut_and_the_index_comes_last(self):
        """A device that reads the index finds every part it names."""
        self.publish(b'abcdefghij')
        checksum = hashlib.sha256(b'abcdefghij').hexdigest()
        self.assertEqual([self.cloud.stored[f'{checksum}-{number}'][1] for number in range(3)], [b'abcd', b'efgh', b'ij'])
        self.assertEqual(self.cloud.stored['index'], ('_me', self.content))
        self.assertEqual(len(self.cloud.stored), 5)
        self.assertEqual(self.cloud.log[-1], ('forceReplace', 'index'))

    def wait(self, hours):
        """Lets the index in use grow older."""
        self.cloud.indexed -= hours * 3600

    def test_the_parts_before_stay_for_one_more_time(self):
        """A device can still load what the index before named."""
        first = self.publish(b'first')
        self.wait(hours=24 * 7)
        second = self.publish(b'second')
        self.assertLessEqual(first | second, set(self.cloud.stored))
        self.wait(hours=24 * 7)
        third = self.publish(b'third')
        self.assertEqual(set(self.cloud.stored), second | third | {'index'})
        self.assertLess(self.cloud.log.index(('forceReplace', 'index')), min(i for i, (kind, _) in enumerate(self.cloud.log) if kind == 'forceDelete'))

    def test_the_same_again_removes_nothing(self):
        """A device may still load what the index before named, however old the present one is."""
        first, second = self.publish(b'first'), self.publish(b'second')
        self.wait(hours=24 * 7)
        self.publish(b'second')
        self.assertEqual(self.cloud.log, [])
        self.assertLessEqual(first | second, set(self.cloud.stored))

    def test_what_was_replaced_stays_for_a_day(self):
        """Two runs in short order take nothing from a device that still loads what was in use before both."""
        first = self.publish(b'first')
        self.wait(hours=24 * 7)
        second = self.publish(b'second')
        self.wait(hours=23)
        third = self.publish(b'third')
        self.assertEqual(set(self.cloud.stored), first | second | third | {'index'})
        self.wait(hours=25)
        fourth = self.publish(b'fourth')
        self.assertEqual(set(self.cloud.stored), third | fourth | {'index'})

    def test_a_refusal_names_the_role_that_may_be_missing(self):
        """CloudKit only says that access is denied."""
        self.cloud.refused = hashlib.sha256(b'first').hexdigest() + '-0'
        with self.assertRaisesRegex(PublishError, '^ACCESS_DENIED[.] Check the DirectoryPublisher role$'):
            self.publish(b'first')

    def test_what_is_there_is_not_uploaded_again(self):
        """Only a part that is missing or cut off is."""
        self.publish(b'abcdefghij')
        self.publish(b'abcdefghij')
        self.assertEqual(self.cloud.log, [])
        name = hashlib.sha256(b'abcdefghij').hexdigest() + '-1'
        self.cloud.stored[name] = ('_me', b'e')
        self.publish(b'abcdefghij')
        self.assertEqual(self.cloud.log, [('forceReplace', name)])

    def test_a_refused_or_lost_part_leaves_the_index_alone(self):
        """The directory before stays in use."""
        self.publish(b'first')
        before = self.cloud.stored['index']
        name = hashlib.sha256(b'second').hexdigest() + '-1'
        self.cloud.refused = name
        with self.assertRaisesRegex(PublishError, 'ACCESS_DENIED'):
            self.publish(b'second')
        self.cloud.refused, self.cloud.lost = None, name
        with self.assertRaisesRegex(PublishError, 'Not all parts'):
            self.publish(b'second')
        self.assertEqual(self.cloud.stored['index'], before)

    def test_records_of_somebody_else(self):
        """They are never taken for ours, and never removed, which only their creator can."""
        self.cloud.stored['other'] = ('_stranger', b'x')
        self.publish(b'first')
        self.assertIn('Some records are not from this key', self.output)
        self.assertIn('other', self.cloud.stored)
        self.cloud.stored[hashlib.sha256(b'next').hexdigest() + '-0'] = ('_stranger', b'next')
        with self.assertRaisesRegex(PublishError, 'somebody else'):
            self.publish(b'next')
        self.cloud.stored['index'] = ('_stranger', b'{}')
        with self.assertRaisesRegex(PublishError, '^The index belongs to somebody else$'):
            publish.current(self.cloud, '_me')

    def test_no_message_has_a_checksum(self):
        """With the checksum of a catalog everybody can find the private list by trying. CloudKit repeats it in its answers."""
        checksum = hashlib.sha256(b'first').hexdigest()
        self.cloud.refused = f'{checksum}-0'
        with self.assertRaises(PublishError) as refused:
            self.publish(b'first')
        self.cloud.refused = None
        self.cloud.stored[f'{checksum}-0'] = ('_stranger', b'firs')
        with self.assertRaises(PublishError) as foreign:
            self.publish(b'first')
        self.publish(b'second')
        reply = urllib.error.HTTPError('https://cloud.example', 400, '', {}, io.BytesIO(b'x' * 470 + checksum.encode()))
        with unittest.mock.patch('urllib.request.urlopen', side_effect=reply), self.assertRaises(PublishError) as answered:
            publish.answer(lambda: 'request')
        for message in (str(refused.exception), str(foreign.exception), self.output, str(answered.exception)):
            with self.subTest(message=message):
                self.assertTrue(message)
                self.assertNotIn(checksum[:6], message)

    def test_record_errors_keep_names_reasons_and_unknown_codes_private(self):
        """Both lookup and modification may return private details in any field."""
        # The same failed response can arrive for either request.
        failed = {'records': [{'recordName': 'private', 'reason': 'private', 'serverErrorCode': 'private'}]}
        with unittest.mock.patch.object(self.cloud, 'ask', return_value=failed):
            for operation in (self.cloud.records, self.cloud.modify):
                with self.subTest(operation=operation), self.assertRaises(PublishError) as caught:
                    operation(['private'])
                self.assertEqual(str(caught.exception), 'CloudKit record request failed')

    def command(self, *arguments, **environment):
        """Run the publisher with invented credentials and storage. Return the public log and exit message."""
        # The entire environment is synthetic, including any workflow variables under test.
        settings = {'CLOUDKIT_KEY': 'fake', 'CLOUDKIT_KEY_ID': 'fake', **environment}
        with (unittest.mock.patch.object(publish.os, 'environ', settings),
              unittest.mock.patch.object(sys, 'argv', ['publish.py', *map(str, arguments)]),
              unittest.mock.patch.object(publish, 'Cloud', return_value=self.cloud),
              contextlib.redirect_stdout(io.StringIO()) as output,
              contextlib.redirect_stderr(output)):
            try:
                publish.main()
            except SystemExit as error:
                return output.getvalue(), str(error)
            except Exception:
                self.fail('An exception escaped the command and would print a traceback')
            return output.getvalue(), None

    def test_unexpected_error_does_not_escape_the_command(self):
        """Malformed server replies may expose private text in a traceback."""
        with unittest.mock.patch.object(self.cloud, 'user', side_effect=ValueError('private')):
            self.assertEqual(self.command('development', '--previous', 'unused'), ('', 'Directory operation failed'))

    def test_only_a_verified_index_allows_cleanup(self):
        """An acknowledged upload can be missing. The last working directory and its parts must stay."""
        self.publish(b'first')
        self.wait(hours=25)
        self.cloud.stored['old'] = ('_me', b'old')
        self.cloud.lost = 'index'
        with self.assertRaisesRegex(PublishError, 'previous index is still in use'):
            self.publish(b'second')
        self.assertIn('old', self.cloud.stored)

    def test_no_cleanup_when_index_cannot_be_confirmed(self):
        """A missing readback must not lead to claims about what devices now use."""
        with unittest.mock.patch.object(self.cloud, 'content', side_effect=ValueError('private')):
            with self.assertRaisesRegex(PublishError, 'active index is unknown'):
                self.publish(b'first')

    def test_lost_confirmation_after_commit(self):
        """A timeout after the write does not prove that the write failed."""
        # Fail after the fake server saves the index, before it sends its reply.
        modify = self.cloud.records_modify

        def lose_reply(body):
            """Apply the submitted records and drop the reply only for the index."""
            result = modify(body)
            if 'index' in self.cloud.stored:
                raise TimeoutError('private')
            return result

        with unittest.mock.patch.object(self.cloud, 'records_modify', lose_reply):
            self.publish(b'first')
        self.assertIn('new index is in use', self.output)
        self.assertNotIn('private', self.output)

    def test_cleanup_failure_reports_the_active_index(self):
        """Failure to remove an unused part must not announce a rollback."""
        self.cloud.stored['old'] = ('_me', b'old')
        self.cloud.refused = 'old'
        try:
            self.publish(b'first')
        except PublishError:
            self.fail('Cleanup failed after the new index was saved')
        self.assertIn('new index is in use', self.output)
        self.assertIn('cleanup failed', self.output)
        self.assertEqual(self.cloud.stored['index'], ('_me', self.content))

    def test_production_requires_the_exact_development_run_and_attempt(self):
        """Another build of the same export, even on a rerun, needs its own review."""
        with tempfile.TemporaryDirectory() as temporary:
            # Use two fake databases so a refused promotion has observable consequences.
            development, production = self.cloud, FakeCloud()
            folder = pathlib.Path(temporary)
            summary = folder / 'output'
            index = folder / 'index.json'
            # The public counts and date stay identical across all attempts.
            data = b'abcd'
            (folder / 'de.tsv.xz').write_bytes(data)
            index.write_text(json.dumps({'date': '2026-01-01', 'catalogs': [
                {'language': 'de', 'size': len(data), 'count': 1, 'sha256': hashlib.sha256(data).hexdigest()}]}))
            for run, attempt in (('11', '1'), ('12', '1'), ('12', '2')):
                self.assertIsNone(self.command('development', folder, GITHUB_RUN_ID=run, GITHUB_RUN_ATTEMPT=attempt,
                                               GITHUB_OUTPUT=str(summary))[1])
                self.assertTrue(summary.exists(), 'No public summary prepared')
                self.assertEqual(json.loads(summary.read_text().splitlines()[-1].removeprefix('summary=')),
                                 {'publication': f'{run}-{attempt}', 'database': '2026-01-01',
                                  'podcasts': 1, 'languages': {'de': 1}})
            # Promote only the files fetched from the active Development index.
            fetched = folder / 'fetched'
            self.assertIsNone(self.command('development', '--fetch', fetched)[1])
            self.cloud = production
            with unittest.mock.patch('urllib.request.urlopen', production.open):
                for date, wanted in (('2026-01-01', '11-1'), ('2026-01-01', '12-1'), ('2026-01-02', '12-2'),
                                     ('2026-01-01', '')):
                    with self.subTest(date=date, wanted=wanted):
                        self.assertIsNotNone(self.command('production', fetched, EXPECTED_DATABASE=date,
                                                          EXPECTED_PUBLICATION=wanted)[1])
                        self.assertEqual(production.stored, {})
                self.assertIsNone(self.command('production', fetched, EXPECTED_DATABASE='2026-01-01',
                                               EXPECTED_PUBLICATION='12-2')[1])
            self.assertEqual(development.stored, production.stored)

    def test_legacy_index_is_readable_but_cannot_be_promoted(self):
        """A date alone identifies no individual publication."""
        self.publish(b'first')
        with tempfile.TemporaryDirectory() as temporary:
            # Preserve the old bytes for readers while refusing an unreviewable release.
            folder = pathlib.Path(temporary)
            publish.fetch(self.cloud, folder)
            self.assertEqual((folder / 'index.json').read_bytes(), self.content)
            self.assertIsNotNone(self.command('production', folder, EXPECTED_DATABASE='2026-01-01',
                                              EXPECTED_PUBLICATION='12-2')[1])

    def test_summary_failure_happens_before_upload(self):
        """If the runner cannot save the summary, the new index must not become active."""
        with tempfile.TemporaryDirectory() as temporary:
            # A directory in place of the workflow output file makes writing fail.
            folder = pathlib.Path(temporary)
            (folder / 'index.json').write_text('{"date":"2026-01-01","catalogs":[]}')
            self.assertIsNotNone(self.command('development', folder, GITHUB_RUN_ID='11', GITHUB_RUN_ATTEMPT='1',
                                              GITHUB_OUTPUT=temporary)[1])
            self.assertEqual(self.cloud.stored, {})

    def fetch(self):
        """Reads back what is published and returns the files by name."""
        with tempfile.TemporaryDirectory() as folder:
            publish.fetch(self.cloud, pathlib.Path(folder))
            return {path.name: path.read_bytes() for path in pathlib.Path(folder).iterdir()}

    def test_what_is_published_comes_back_unchanged(self):
        """Production gets exactly the files that were tried in Development."""
        with self.assertRaisesRegex(PublishError, 'Nothing is published'):
            self.fetch()
        self.publish(b'abcdefghij')
        self.assertEqual(self.fetch(), {'de.tsv.xz': b'abcdefghij', 'addresses-0.bin': b'12', 'index.json': self.content})

    def test_a_missing_or_changed_part_does_not_come_back(self):
        """Half a directory must never get into Production."""
        self.publish(b'abcdefghij')
        name = hashlib.sha256(b'abcdefghij').hexdigest() + '-1'
        for stored in (('_me', b'eXgh'), None):
            self.cloud.stored[name] = stored
            if not stored:
                del self.cloud.stored[name]
            with self.subTest(stored=stored), self.assertRaisesRegex(PublishError, '^A file differs from the index$'):
                self.fetch()

    def test_a_file_that_differs_from_the_index_is_not_uploaded(self):
        """Nothing at all is changed."""
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            (folder / 'de.tsv.xz').write_bytes(b'other')
            (folder / 'index.json').write_text(json.dumps({'catalogs': [{'language': 'de', 'size': 5, 'sha256': '0'}]}))
            with self.assertRaisesRegex(PublishError, '^A file differs from the index$'):
                publish.publish(self.cloud, folder)
        self.assertEqual(self.cloud.stored, {})

    def test_the_index_in_use(self):
        """There is none before the first upload."""
        self.assertIsNone(publish.current(self.cloud, '_me')[0])
        self.publish(b'first')
        self.assertEqual(publish.current(self.cloud, '_me')[0], self.content)


class RequestTests(unittest.TestCase):
    """Signatures, attempts and what the app expects."""

    def test_a_request_is_signed_as_apple_describes(self):
        """Date, checksum of the body and path, separated by colons."""
        with tempfile.TemporaryDirectory() as folder:
            key, public, signature = (pathlib.Path(folder) / name for name in ('key.pem', 'public.pem', 'signature'))
            subprocess.run(['openssl', 'ecparam', '-name', 'prime256v1', '-genkey', '-noout', '-out', key], check=True, capture_output=True)
            subprocess.run(['openssl', 'ec', '-in', key, '-pubout', '-out', public], check=True, capture_output=True)
            requests = []

            def urlopen(request, timeout):
                requests.append(request)
                return io.BytesIO(b'{"records": []}')
            with unittest.mock.patch('urllib.request.urlopen', urlopen):
                publish.Cloud('development', 'the-id', key.read_text().strip()).records(['index'])
            request, = requests
            path = '/database/1/iCloud.work.layered.playable/development/public/records/lookup'
            self.assertEqual(request.full_url, 'https://api.apple-cloudkit.com' + path)
            self.assertEqual(request.get_header('X-apple-cloudkit-request-keyid'), 'the-id')
            date = request.get_header('X-apple-cloudkit-request-iso8601date')
            self.assertRegex(date, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
            signature.write_bytes(base64.b64decode(request.get_header('X-apple-cloudkit-request-signaturev1')))
            message = f'{date}:{base64.b64encode(hashlib.sha256(request.data).digest()).decode()}:{path}'
            result = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', public, '-signature', signature], input=message.encode(), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_key_that_is_none(self):
        """The message does not repeat it."""
        with self.assertRaises(PublishError) as caught:
            publish.Cloud('development', 'id', 'secret words').sign('x')
        self.assertNotIn('secret', str(caught.exception))

    def test_a_busy_server_is_asked_again(self):
        """A refusal is final."""
        def error(code):
            return urllib.error.HTTPError('https://cloud.example', code, '', {}, io.BytesIO(b'why'))
        for answers, expected in (([error(503), OSError('gone'), io.BytesIO(b'yes')], b'yes'),
                                  ([error(503) for _ in range(3)], 'HTTP 503$'), ([error(403)], 'HTTP 403$')):
            with unittest.mock.patch('urllib.request.urlopen', side_effect=answers) as urlopen, unittest.mock.patch('time.sleep'):
                if isinstance(expected, bytes):
                    self.assertEqual(publish.answer(lambda: 'request', waits=(1, 1)), expected)
                else:
                    with self.assertRaisesRegex(PublishError, expected):
                        publish.answer(lambda: 'request', waits=(1, 1))
                self.assertEqual(urlopen.call_count, len(answers))

    def test_only_safe_transport_errors_reach_the_log(self):
        """Neither an HTTP response nor a short read may reveal catalog data."""
        # Invented failures include private text, an upload URL and a byte count.
        failures = (
            (urllib.error.HTTPError('https://cloud.example', 400, 'private', {}, io.BytesIO(b'private')), 'CloudKit HTTP 400'),
            (OSError('private'), 'CloudKit connection failed'),
            (http.client.IncompleteRead(b'private', 23), 'CloudKit connection failed'),
        )
        for failure, message in failures:
            with self.subTest(message=message), unittest.mock.patch('urllib.request.urlopen', side_effect=failure):
                with self.assertRaises(PublishError) as caught:
                    publish.answer(lambda: 'request', waits=())
                self.assertEqual(str(caught.exception), message)

    def test_only_addresses_of_the_web_are_opened(self):
        """`urlopen` would also read a file of this computer."""
        with self.assertRaises(PublishError):
            publish.web('file:///etc/passwd')

    def test_the_schema_has_what_is_written(self):
        """The names of type, field and role, and who may do what."""
        schema = SCHEMA.read_text(encoding='utf-8')
        self.assertIn(f'RECORD TYPE {publish.RECORD_TYPE} (', schema)
        self.assertRegex(schema, rf'\n\s+{publish.FIELD} +ASSET')
        self.assertIn(f'CREATE ROLE {publish.ROLE};', schema)
        self.assertEqual(re.findall(r'GRANT (.+) TO (.+?),?\n', schema), [('READ', '"_world"'), ('CREATE', publish.ROLE), ('WRITE', '"_creator"')])


if __name__ == '__main__':
    unittest.main()
