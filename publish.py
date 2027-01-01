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
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

HOST = 'https://api.apple-cloudkit.com'
CONTAINER = 'iCloud.work.layered.playable'
RECORD_TYPE = 'Directory'
FIELD = 'data'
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
#: How much of an answer a message repeats.
REPLY_LIMIT = 500
#: How much of an answer is read for that. A checksum that is cut off here is far behind what the message repeats.
REPLY_READ = 10_000
#: A checksum in a message, also as the beginning of the name of a part.
CHECKSUM = re.compile('[0-9a-f]{64}')


class PublishError(Exception):
    """The directory could not be published or read. What devices load is still complete."""

    def __init__(self, message):
        """Takes the message and leaves out every checksum in it."""
        super().__init__(without_checksums(message))


def without_checksums(text):
    """Returns the text with a word in the place of every checksum."""
    return CHECKSUM.sub('<checksum>', text)


def answer(request, waits=WAITS):
    """Returns the body of the answer to a request, which is made anew where the server is only busy.

    `request` is called for every attempt, because a signature is valid for a few minutes only.
    """
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(request(), timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            reply = without_checksums(error.read(REPLY_READ).decode('utf-8', 'replace'))[:REPLY_LIMIT]
            problem, is_passing = f'{error.code} {reply}', error.code in PASSING
        except (OSError, http.client.HTTPException) as error:
            problem, is_passing = str(error) or type(error).__name__, True
        if not is_passing or wait is None:
            # The address of an upload is a secret for some minutes, so it is not told.
            raise PublishError(f'CloudKit answered: {problem}')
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
                if record.get('serverErrorCode') not in (None, 'NOT_FOUND'):
                    raise PublishError(f"{record.get('recordName')}: {record['serverErrorCode']}")
                if 'serverErrorCode' not in record:
                    found[record['recordName']] = record
        return found

    def all_records(self):
        """Yields every record of the type without its content. The newest can be missing, because CloudKit lists them later."""
        body = {'query': {'recordType': RECORD_TYPE}, 'desiredKeys': [], 'resultsLimit': BATCH}
        while True:
            result = self.ask('records/query', body)
            yield from result['records']
            if not result.get('continuationMarker'):
                return
            body['continuationMarker'] = result['continuationMarker']

    def modify(self, operations):
        """Changes records and raises PublishError where one of them stays as it was."""
        for start in range(0, len(operations), BATCH):
            result = self.ask('records/modify', {'operations': operations[start:start + BATCH]})
            for record in result['records']:
                if 'serverErrorCode' in record:
                    raise PublishError(f"{record.get('recordName')}: {record['serverErrorCode']} {record.get('reason', '')}")

    def save(self, name, data):
        """Writes a record, also in the place of one that is there. Raises PublishError with the likely cause where that is denied."""
        try:
            self.upload(name, data)
        except PublishError as error:
            if 'ACCESS_DENIED' not in str(error):
                raise
            raise PublishError(f'{error}. Most likely the user of this key, {self.user()}, does not have the role {ROLE} '
                               'in this environment. The CloudKit Console gives it, in the record of that user') from error

    def upload(self, name, data):
        """Loads the content up and makes the record that has it."""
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
        raise PublishError(f'The index belongs to {creator(record)} and not to this key')
    # Without a time the index counts as new, so nothing is removed too early.
    return cloud.content(record), record.get('modified', {}).get('timestamp', time.time() * 1000) / 1000


def creator(record):
    """Returns the name of the user who made a record."""
    return record.get('created', {}).get('userRecordName')


def missing(cloud, user, sizes):
    """Returns which of the parts are not there in full. `sizes` has the number of bytes for each name."""
    found = cloud.records(sorted(sizes))
    foreign = [name for name, record in found.items() if creator(record) != user]
    if foreign:
        raise PublishError(f'{len(foreign)} parts belong to somebody else')
    return {name for name, size in sizes.items()
            if name not in found or found[name].get('fields', {}).get(FIELD, {}).get('value', {}).get('size') != size}


def verify(data, name, size, checksum):
    """Raises PublishError where a file is not the one in the index."""
    if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
        raise PublishError(f'{name} is not the file that the index describes')


def publish(cloud, folder):
    """Uploads the catalogs of a folder and removes those that no device needs any more."""
    content = (folder / 'index.json').read_bytes()
    index = json.loads(content)
    for name, size, checksum in files(index):
        verify((folder / name).read_bytes(), name, size, checksum)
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
    cloud.save(INDEX, content)
    if not is_settled:
        print('The index before was in use for less than a day, so nothing is removed')
        return
    needed = {INDEX} | names(index) | names(json.loads(before) if before else {})
    records = list(cloud.all_records())
    # Only who made a record can remove it.
    strangers = sum(creator(record) != user for record in records)
    if strangers:
        print(f'Warning: {strangers} records are not from this key')
    old = [record['recordName'] for record in records if creator(record) == user and record['recordName'] not in needed]
    cloud.modify([{'operationType': 'forceDelete', 'record': {'recordName': name}} for name in old])
    print('The new index is in use, and the old parts are removed')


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
        verify(data, name, size, checksum)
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
    cloud = Cloud(options.environment, key_id, key)
    try:
        if options.folder:
            publish(cloud, options.folder)
        elif options.fetch:
            options.fetch.mkdir()
            fetch(cloud, options.fetch)
        elif index := current(cloud, cloud.user())[0]:
            options.previous.write_bytes(index)
        else:
            print('Nothing is published yet')
    except PublishError as error:
        sys.exit(f'The directory before stays in use: {error}')


if __name__ == '__main__':
    main()
