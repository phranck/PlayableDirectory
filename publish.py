#!/usr/bin/env python3
"""Puts the catalogs of build_directory.py into the public CloudKit database, where Playable loads them.

There is one record type, `Directory`, with the file in `data`. The record `index` has `index.json`. Every other file is
cut into parts named `<checksum of the whole file>-<number from 0>`, so a new file never takes the place of one that a
device still loads. The index comes after all parts. Only then the parts leave that neither it nor the index before names,
and only where the index before was in use for a day. Publishing the same again removes nothing.

CLOUDKIT_KEY_ID and CLOUDKIT_KEY have the server-to-server key of the environment.

Messages end up in logs that everybody can read, so none has a checksum. build_directory.py explains what it would give away.
"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus

#: Only this CloudKit endpoint receives signed requests.
HOST = 'https://api.apple-cloudkit.com'
#: Both environments use the app's container.
CONTAINER = 'iCloud.work.layered.playable'
#: The schema in `Directory.ckdb` stores both parts and the index under this type.
RECORD_TYPE = 'Directory'
#: The asset field holds the exact bytes that devices download.
FIELD = 'data'
#: Only this record has a fixed name. Replacing it switches the active directory.
INDEX = 'index'
#: Who may create records. Directory.ckdb defines the role, and the CloudKit Console gives it to the user of the key.
ROLE = 'DirectoryPublisher'
#: The app has the same number. CloudKit takes at most 15 MB for an asset from a server.
PART_SIZE = 10_000_000
#: CloudKit allows this many records in a request.
BATCH = 200
#: For how long parts stay after another index took their place, in seconds. Until then a device may still load them.
GRACE = 24 * 3600
#: How long to wait before each further attempt, in seconds.
WAITS = (2, 10, 30, 60)
#: Answers after which the same request can succeed later.
PASSING = (429, 500, 502, 503, 504)
#: Both GitHub identifiers are positive decimal numbers. No file data enters the publication ID.
PUBLICATION = re.compile(r'[1-9][0-9]*-[1-9][0-9]*')


class PublishError(Exception):
    """A public diagnostic. Only fixed messages and standard HTTP status numbers may appear here."""


def check_record(record):
    """Reject a failed CloudKit record without repeating its name, reason or an unknown code."""
    if record.get('serverErrorCode') == 'ACCESS_DENIED':
        raise PublishError(f'ACCESS_DENIED. Check the {ROLE} role')
    if 'serverErrorCode' in record:
        raise PublishError('CloudKit record request failed')


def answer(request, waits=WAITS):
    """Returns the body of the answer to a request, which is made anew where the server is only busy.

    `request` is called for every attempt, because a signature is valid for a few minutes only.
    """
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(request(), timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            error.close()
            # Only a recognized status number can leave the request. Bodies may contain signed URLs.
            problem = 'CloudKit HTTP error'
            if isinstance(error.code, int) and error.code in HTTPStatus:
                problem = f'CloudKit HTTP {HTTPStatus(error.code).value}'
            is_passing = error.code in PASSING
        except (OSError, http.client.HTTPException):
            problem, is_passing = 'CloudKit connection failed', True
        if not is_passing or wait is None:
            raise PublishError(problem)
        time.sleep(wait)


class Cloud:
    """The public database of one environment."""

    def __init__(self, environment, key_id, key):
        """Takes the ID of the server-to-server key and the key itself as PEM."""
        self.path = f'/database/1/{CONTAINER}/{environment}/public/'
        self.key_id, self.key = key_id, key.strip() + '\n'

    def sign(self, message):
        """Returns the signature of a message in Base64."""
        with tempfile.NamedTemporaryFile('w', suffix='.pem') as file:
            file.write(self.key)
            file.flush()
            result = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', file.name], input=message.encode(), capture_output=True)
        if result.returncode:
            raise PublishError('The key cannot sign. It has to be the whole private key as PEM')
        return base64.b64encode(result.stdout).decode()

    def ask(self, subpath, body=None):
        """Returns the answer to a signed request, a GET without a body."""
        data = b'' if body is None else json.dumps(body).encode()

        def request():
            date = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            checksum = base64.b64encode(hashlib.sha256(data).digest()).decode()
            return urllib.request.Request(HOST + self.path + subpath, data=None if body is None else data, headers={
                'Content-Type': 'application/json', 'X-Apple-CloudKit-Request-KeyID': self.key_id,
                'X-Apple-CloudKit-Request-ISO8601Date': date,
                'X-Apple-CloudKit-Request-SignatureV1': self.sign(f'{date}:{checksum}:{self.path}{subpath}')})
        return json.loads(answer(request))

    def user(self):
        """Returns the name of the user who writes with this key."""
        return self.ask('users/caller')['userRecordName']

    def records(self, names):
        """Returns those of the named records that exist, by name."""
        found = {}
        for start in range(0, len(names), BATCH):
            result = self.ask('records/lookup', {'records': [{'recordName': name} for name in names[start:start + BATCH]]})
            for record in result['records']:
                if record.get('serverErrorCode') != 'NOT_FOUND':
                    check_record(record)
                    found[record['recordName']] = record
        return found

    def all_records(self):
        """Yields every record of the type without its content. The newest can be missing, because CloudKit lists them later."""
        body = {'query': {'recordType': RECORD_TYPE}, 'desiredKeys': [], 'resultsLimit': BATCH}
        while True:
            result = self.ask('records/query', body)
            for record in result['records']:
                check_record(record)
                yield record
            if not result.get('continuationMarker'):
                return
            body['continuationMarker'] = result['continuationMarker']

    def modify(self, operations):
        """Changes records and raises PublishError where one of them stays as it was."""
        for start in range(0, len(operations), BATCH):
            result = self.ask('records/modify', {'operations': operations[start:start + BATCH]})
            for record in result['records']:
                check_record(record)

    def save(self, name, data):
        """Upload `data` and replace the record named by `name` with its asset. A lost reply leaves the result uncertain."""
        token = {'recordName': name, 'recordType': RECORD_TYPE, 'fieldName': FIELD}
        address = self.ask('assets/upload', {'tokens': [token]})['tokens'][0]['url']
        asset = json.loads(answer(lambda: urllib.request.Request(web(address), data=data, headers={'Content-Type': 'application/octet-stream'})))
        self.modify([{'operationType': 'forceReplace', 'record': {
            'recordName': name, 'recordType': RECORD_TYPE, 'fields': {FIELD: {'value': asset['singleFile']}}}}])

    def content(self, record):
        """Returns the file of a record."""
        address = record['fields'][FIELD]['value']['downloadURL'].replace('${f}', FIELD)
        return answer(lambda: urllib.request.Request(web(address)))


def web(address):
    """Returns an address from CloudKit. It must be one of the web, because `urlopen` also opens files."""
    if not address.startswith('https://'):
        raise PublishError('CloudKit named an address without https')
    return address


def files(index):
    """Yields the name, the size and the checksum of every file in an index."""
    for entry in index.get('catalogs', []):
        yield f"{entry['language']}.tsv.xz", entry['size'], entry['sha256']
    for entry in index.get('addresses', []):
        yield f"addresses-{entry['digits']}.bin", entry['size'], entry['sha256']


def parts(size, checksum):
    """Yields the name of the record and the range of bytes of each part of a file."""
    for number, start in enumerate(range(0, size, PART_SIZE)):
        yield f'{checksum}-{number}', start, min(start + PART_SIZE, size)


def names(index):
    """Returns the names of all parts that an index needs."""
    return {name for _, size, checksum in files(index) for name, _, _ in parts(size, checksum)}


def current(cloud, user):
    """Returns the index in use as bytes and when it was written, in seconds, or None and 0 before the first one.

    Raises PublishError where somebody else made it.
    """
    record = cloud.records([INDEX]).get(INDEX)
    if not record:
        return None, 0
    if creator(record) != user:
        raise PublishError('The index belongs to somebody else')
    # Without a time the index counts as new, so nothing is removed too early.
    return cloud.content(record), record.get('modified', {}).get('timestamp', time.time() * 1000) / 1000


def creator(record):
    """Returns the name of the user who made a record."""
    return record.get('created', {}).get('userRecordName')


def missing(cloud, user, sizes):
    """Returns which of the parts are not there in full. `sizes` has the number of bytes for each name."""
    found = cloud.records(sorted(sizes))
    if any(creator(record) != user for record in found.values()):
        raise PublishError('Some parts belong to somebody else')
    return {name for name, size in sizes.items()
            if name not in found or found[name].get('fields', {}).get(FIELD, {}).get('value', {}).get('size') != size}


def verify(data, size, checksum):
    """Reject file bytes whose length or digest differs from the index. Keep all three values private."""
    if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
        raise PublishError('A file differs from the index')


def activate(cloud, user, before, content):
    """Replace the index and verify its bytes with the same CloudKit user.

    A lost reply can follow a successful write. Only a readback matching `content` allows cleanup.
    A match with `before` confirms the old state. Any other result leaves the active index unknown.
    """
    try:
        cloud.save(INDEX, content)
    except Exception:
        # Even a failed request can have reached the server. Check before reporting its outcome.
        print('The index write returned an error. Checking the active index.')
    try:
        active, _ = current(cloud, user)
    except Exception:
        raise PublishError('The active index is unknown') from None
    if active == content:
        print('The new index is in use')
        return
    if active == before:
        raise PublishError('The previous index is still in use' if before else 'No index is in use')
    raise PublishError('The active index is unknown')


def publication(index, environment):
    """Prepare a Development index or verify a Production promotion before any CloudKit write.

    Development uses the GitHub run and attempt to identify a build independently of its content.
    Write only public counts and publication details to the step output. Production must match both
    reviewed fields and keeps the original index bytes. Reject legacy indexes for promotion only.
    """
    if environment == 'production':
        # The operator supplies both values from the reviewed summary.
        wanted = os.environ.get('EXPECTED_PUBLICATION', '')
        if (not PUBLICATION.fullmatch(wanted) or index.get('publication') != wanted
                or not index.get('date') or index['date'] != os.environ.get('EXPECTED_DATABASE')):
            raise PublishError('Development does not match the reviewed publication')
        return
    # A rerun of the same workflow keeps the run ID but increments its attempt.
    identifier = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if not PUBLICATION.fullmatch(identifier):
        raise PublishError('Invalid workflow run or attempt')
    index['publication'] = identifier
    # Only the public fields belong in the repository. No catalog metadata passes through wholesale.
    counts = {entry['language']: entry['count'] for entry in index['catalogs']}
    summary = {'database': index['date'], 'publication': identifier, 'podcasts': sum(counts.values()), 'languages': counts}
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print('summary=' + json.dumps(summary), file=output)


def publish(cloud, folder, environment=None):
    """Upload a complete folder to CloudKit and retire obsolete parts after verification.

    The workflow supplies `development` to stamp its index or `production` to verify it.
    Without an environment, use the exact bytes in the folder.
    """
    content = (folder / 'index.json').read_bytes()
    index = json.loads(content)
    if environment:
        publication(index, environment)
        if environment == 'development':
            content = (json.dumps(index, indent=1) + '\n').encode()
    for name, size, checksum in files(index):
        verify((folder / name).read_bytes(), size, checksum)
    user = cloud.user()
    before, written = current(cloud, user)

    sizes = {part: end - start for _, size, checksum in files(index) for part, start, end in parts(size, checksum)}
    absent = missing(cloud, user, sizes)
    for name, size, checksum in files(index):
        for part, start, end in parts(size, checksum):
            if part in absent:
                with (folder / name).open('rb') as file:
                    file.seek(start)
                    cloud.save(part, file.read(end - start))
    if absent and missing(cloud, user, sizes):
        raise PublishError('Not all parts have arrived')
    print('All parts are there')

    if before == content:
        print('This index is in use already, so nothing is removed')
        return
    # What an index replaced can leave once that is a day ago, which is when the next one was written.
    is_settled = time.time() - written >= GRACE
    # Resolve both sets before the switch. Malformed input cannot fail halfway through cleanup.
    needed = {INDEX} | names(index) | names(json.loads(before) if before else {})
    activate(cloud, user, before, content)
    if not is_settled:
        print('The index before was in use for less than a day, so nothing is removed')
        return
    try:
        # Only the creator may remove a record. Leave foreign records untouched.
        records = list(cloud.all_records())
        if any(creator(record) != user for record in records):
            print('Warning: Some records are not from this key')
        old = [record['recordName'] for record in records if creator(record) == user and record['recordName'] not in needed]
        cloud.modify([{'operationType': 'forceDelete', 'record': {'recordName': name}} for name in old])
    except Exception:
        print('::warning::Old part cleanup failed. The new index is in use.')


def fetch(cloud, folder):
    """Writes the directory in use into an empty folder, every file exactly as it was published.

    Raises PublishError where none is in use or a file is not whole.
    """
    content, _ = current(cloud, cloud.user())
    if not content:
        raise PublishError('Nothing is published yet')
    index = json.loads(content)
    found = cloud.records(sorted(names(index)))
    for name, size, checksum in files(index):
        data = b''.join(cloud.content(found[part]) for part, _, _ in parts(size, checksum) if part in found)
        verify(data, size, checksum)
        (folder / name).write_bytes(data)
    # The index comes last, so a folder with one is complete.
    (folder / 'index.json').write_bytes(content)


def main():
    """Publishes a folder, or fetches the directory or the index in use."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('environment', choices=('development', 'production'))
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('folder', type=pathlib.Path, nargs='?', help='result of build_directory.py, which is published')
    action.add_argument('--previous', type=pathlib.Path, help='writes the index in use to this file, where there is one')
    action.add_argument('--fetch', type=pathlib.Path, help='writes all files in use into this new folder')
    options = parser.parse_args()
    key_id, key = os.environ.get('CLOUDKIT_KEY_ID'), os.environ.get('CLOUDKIT_KEY')
    if not key_id or not key:
        parser.error('CLOUDKIT_KEY_ID and CLOUDKIT_KEY are needed')
    try:
        cloud = Cloud(options.environment, key_id, key)
        if options.folder:
            publish(cloud, options.folder, options.environment)
        elif options.fetch:
            options.fetch.mkdir()
            fetch(cloud, options.fetch)
        elif index := current(cloud, cloud.user())[0]:
            options.previous.write_bytes(index)
        else:
            print('Nothing is published yet')
    except PublishError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        # Parsing, file and library errors may carry private data in both the text and the traceback.
        raise SystemExit('Directory operation failed') from None


if __name__ == '__main__':
    main()
