#!/usr/bin/env bash
#
#  build.sh
#  Loads the database of the Podcast Index and the book bindings, and builds the directory from them in a new folder.
#
#      ./build.sh <folder>                     # NEVER_SUGGESTED has the private list
#      ./build.sh <folder> <index.json>        # also compares the numbers of podcasts with the directory in use
#      ./build.sh --without-list <folder>      # to try it: marks nothing, so the result must not be published
#
#  NEVER_SUGGESTED has the ID of a podcast in each line that the app does not suggest. Without it nothing is built.
#  GH_TOKEN, or a login of `gh`, is needed to load the bindings.
#
#  The Podcast Index allows to load, store and pass on this database, also commercially (Terms of Service 2.0).
#

set -euo pipefail

# The weekly export is the only source of podcasts.
readonly DATABASE=https://public.podcastindex.org/podcastindex_feeds.db.tgz
# The Podcast Index answers only programs that say who they are.
readonly AGENT=PlayableDirectory/1.0
# Twice the size of December 2026. A larger database would fill the disk.
readonly MOST_BYTES=11000000000
# How long the database may take to arrive, in seconds.
readonly MOST_SECONDS=3600
# The release `bindings` has a file for each language.
readonly REPOSITORY=phranck/PlayableDirectory

# Stop with status 1 and send the public explanation in `$1` to standard error.
# Keep the private list and anything derived from it out of this argument.
refuse() {
    echo "$1" >&2
    exit 1
}

# No other program gets the private list from the environment.
list=${NEVER_SUGGESTED:-}
unset NEVER_SUGGESTED

# Empty requires the list. Only a trial may build without it.
is_trial=
if [[ ${1:-} == --without-list ]]; then
    is_trial=yes
    shift
fi
if (($# < 1 || $# > 2)); then
    echo 'Usage: build.sh [--without-list] <folder> [<index.json>]' >&2
    exit 64
fi
# The output folder is required. The optional index enables comparison with the last publication.
folder=$1 previous=${2:-}
[[ -n $is_trial || -n $list ]] || refuse 'NEVER_SUGGESTED is missing. It has the private list.'

# Resolve the builder and its inputs relative to this script.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# The database and bindings belong to this invocation and leave with it.
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/directory.XXXXXX")
trap 'rm -rf "$work"' EXIT

gh release download bindings --repo "$REPOSITORY" --pattern '*.json' --dir "$work/bindings"

# Unpacked on the way, the archive needs no space of its own, and nothing in it can choose where it goes.
curl -fsSL --proto '=https' --max-time "$MOST_SECONDS" -A "$AGENT" "$DATABASE" |
    tar -xzO ./podcastindex_feeds.db | head -c "$MOST_BYTES" > "$work/feeds.db" ||
    refuse "The database could not be loaded, or it has more than $MOST_BYTES bytes."

# Both kinds of build use the same public inputs and checks.
arguments=(--minimums "$here/minimums.json" --examples "$here/examples.json" --front "$here/front.json" --bindings "$work"/bindings/*.json)
[[ -z $previous ]] || arguments+=(--previous "$previous")
if [[ -n $is_trial ]]; then
    python3 -B "$here/build_directory.py" "$work/feeds.db" "$folder" "${arguments[@]}"
else
    # The private list never becomes a file and is on no command line.
    python3 -B "$here/build_directory.py" "$work/feeds.db" "$folder" "${arguments[@]}" --unsuggested <(printf '%s\n' "$list")
fi
