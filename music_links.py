"""Turn public music links into tracklists. Reads page metadata only: no accounts, no audio."""
import csv
import html
import io
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

MAX_LINKS = 20
MAX_TRACKS = 500
MIX_SECONDS = 20*60  # Longer uploads are mixes: importing one as a single song is never useful.
FIELDS = ['Artist', 'Title', 'Length', 'Album', 'Artists', 'SetStart', 'SourceURL']
SUPPORTED = 'Spotify, YouTube, SoundCloud, Apple Music, Deezer and Bandcamp'
HOSTS = {'open.spotify.com': 'spotify', 'spotify.link': 'spotify', 'spotify.app.link': 'spotify',
         'youtube.com': 'youtube', 'm.youtube.com': 'youtube', 'music.youtube.com': 'youtube', 'youtu.be': 'youtube',
         'soundcloud.com': 'soundcloud', 'm.soundcloud.com': 'soundcloud', 'on.soundcloud.com': 'soundcloud',
         'music.apple.com': 'apple', 'deezer.com': 'deezer', 'link.deezer.com': 'deezer', 'deezer.page.link': 'deezer',
         'bandcamp.com': 'bandcamp'}
SHORT_LINKS = {'spotify.link', 'spotify.app.link', 'link.deezer.com', 'deezer.page.link'}
TIMESTAMP = re.compile(r'[\[(]?(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])[\])]?')
VIDEO_WORDS = {'official', 'oficial', 'music', 'video', 'videoclip', 'clip', 'audio', 'lyric', 'lyrics', 'visualizer',
               'visualiser', 'hd', 'hq', '4k', 'mv', 'm/v', 'with'}


class Unreadable(ValueError):
    """The page loaded but holds no usable track list."""


def find_links(text):
    """Return (service, url) pairs when the text is nothing but links; an ordinary tracklist gives []."""
    links = []
    for token in text.lstrip('\ufeff').split():
        try:
            url = urlsplit(token if '://' in token else 'https://'+token)
            host = (url.hostname or '').casefold().removeprefix('www.')
        except ValueError:
            return []
        service = 'bandcamp' if host.endswith('.bandcamp.com') else HOSTS.get(host)
        if url.scheme not in ('http', 'https') or not (service or '://' in token and '.' in host):
            return []
        links.append((service, host, url))
    result = []
    for service, host, url in links:
        if not service and re.fullmatch(r'/(?:album|track)/[^/]+/?', url.path):
            service = 'bandcamp'  # Artists can use their own domain.
        if not service:
            raise ValueError(f'LiStD cannot read links from {host}. Supported: {SUPPORTED}.')
        # Pages are always read over HTTPS; any user/port part of the link is dropped.
        host = 'www.'+host if host in ('youtube.com', 'deezer.com') else host
        result.append((service, f'https://{host}{url.path}' + (f'?{url.query}' if url.query else '')))
    result = list(dict.fromkeys(result))
    if len(result) > MAX_LINKS:
        raise ValueError(f'Paste up to {MAX_LINKS} links at a time.')
    return result


def fetch(url, body=None, final_url=False):
    # macOS curl uses the system certificates, which the bundled Python does not have.
    command = ['/usr/bin/curl', '--disable', '--silent', '--location', '--compressed', '--globoff', '--proto', '=https',
               '--max-redirs', '8', '--connect-timeout', '15', '--speed-limit', '200', '--speed-time', '15',
               '--max-time', '90', '--max-filesize', '10000000',
               '--user-agent', 'Mozilla/5.0 (Macintosh)', '--header', 'Accept-Language: en',
               '--write-out', '\n%{http_code} %{url_effective}']
    if body is not None:
        command += ['--header', 'Content-Type: application/json', '--data-binary', json.dumps(body)]
    done = subprocess.run(command+['--', url], stdin=subprocess.DEVNULL, capture_output=True)
    shown = url.split('?client_id=')[0]
    if done.returncode == 28:
        raise ValueError(f'{shown} took too long to load. The connection is slow right now; try again in a minute.')
    if done.returncode:
        raise ValueError(f'Could not reach {shown}. Check your internet connection and try again.')
    page, _, tail = done.stdout.decode('utf-8', 'replace').rpartition('\n')
    status, _, address = tail.partition(' ')
    if status != '200':
        raise ValueError(f'{shown} could not be opened (HTTP {status}). Check the link, or try again in a minute.')
    return address if final_url else page


def embedded(page, marker, opening='{'):
    """Decode the JSON value that follows a marker in a page's source."""
    start = page.find(marker)
    start = page.find(opening, start+len(marker)) if start >= 0 else -1
    if start < 0:
        raise Unreadable
    return json.JSONDecoder().raw_decode(page, start)[0]


def walk(value, key):
    if isinstance(value, dict):
        for name, child in value.items():
            if name == key:
                yield child
            yield from walk(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child, key)


def clean(value):
    return ' '.join(value.split()) if isinstance(value, str) else ''


def track(artist, title, length=None, album='', artists='', cue=''):
    # Zero means the service does not know the length.
    return {'Artist': clean(artist), 'Title': clean(title), 'Length': round(length) if length else '',
            'Album': clean(album), 'Artists': clean(artists), 'SetStart': cue}


def named(artist, title):
    return f'{clean(artist)} - {clean(title)}' if clean(artist) else clean(title)


def split_pair(text):
    pair = [part.strip() for part in re.split(r'\s+[-–—]\s+', text, maxsplit=1)]
    return pair if len(pair) == 2 and all(pair) else None


def set_tracks(description, order):
    """Read a mix's timestamped description lines; returns the tracks and how many timestamps there were."""
    tracks, total = [], 0
    for line in (description or '').splitlines():
        found = TIMESTAMP.search(line)
        if not found:
            continue
        total += 1
        content = TIMESTAMP.sub(' ', line).strip(' \t-–—|:•')
        content = re.sub(r'^\d{1,3}[.)]\s+', '', content).strip(' \t-–—|:•')
        pair = split_pair(content)
        # "ID" marks a track nobody has identified, so there is nothing to search for.
        if pair and not any(part.casefold() in ('id', '???', '?') for part in pair):
            artist, title = pair if order == 'artist-title' else pair[::-1]
            tracks.append(track(artist, title, cue=found[0].strip('[]()')))
    return (tracks, total) if total >= 3 else ([], 0)


def upload(title, channel, seconds, description, order, exact_length):
    """One YouTube/SoundCloud upload: a mix with a timestamped tracklist, or a single song."""
    tracks, total = set_tracks(description, order)
    if tracks:
        return clean(title), tracks, total
    if seconds and seconds > MIX_SECONDS:
        raise ValueError(f'“{clean(title)}” is a long mix, and its description has no timestamped “Artist - Title” '
                         'tracklist. Paste the tracklist itself instead.')
    song = song_track(title, channel, seconds if exact_length else None)
    return named(song['Artist'], song['Title']), [song], 1


def song_track(title, channel, seconds=None):
    def tidy(match):
        words = set(match[1].casefold().split())
        return ' ' if words & VIDEO_WORDS and words <= VIDEO_WORDS | {'remaster', 'remastered'} else match[0]

    title = clean(re.sub(r'[\[(]([^\[\]()]*)[\])]', tidy, title))
    pair = split_pair(title)
    artist, title = pair or (re.sub(r'\s+- Topic$|VEVO$', '', clean(channel)), title)
    return track(artist, title, seconds)


def spotify(url, order):
    match = re.search(r'/(track|album|playlist)/([A-Za-z0-9]{22})(?![A-Za-z0-9])', urlsplit(url).path)
    if not match:
        raise ValueError('Use the link of a Spotify track, album or public playlist.')
    kind, key = match.groups()
    data = embedded(fetch(f'https://open.spotify.com/embed/{kind}/{key}'), 'id="__NEXT_DATA__"')
    props = data['props']['pageProps']
    if 'state' not in props:
        raise ValueError(f'Spotify could not open {url}. The {kind} may be private or removed.')
    entity = props['state']['data']['entity']
    title = entity.get('title') or entity['name']
    if kind == 'track':
        artists = [clean(a['name']) for a in entity['artists']]
        return named(artists[0], title), [track(artists[0], title, entity['duration']/1000, artists=', '.join(artists))], 1
    items = entity['trackList']
    # Spotify joins artists with a comma and a no-break space, so "Tyler, The Creator" stays whole.
    tracks = [track(re.split(',\u00a0', item['subtitle'])[0], item['title'], item['duration']/1000,
                    title if kind == 'album' else '', item['subtitle'])
              for item in items if item.get('entityType', 'track') == 'track']
    total = len(items)
    if total >= 100:  # The public player lists at most 100 tracks.
        count = re.search(r'name="music:song_count" content="(\d+)"', fetch(f'https://open.spotify.com/{kind}/{key}'))
        total = max(total, int(count[1])) if count else total
    return named(entity.get('subtitle') if kind == 'album' else '', title), tracks, total


def youtube_entry(item):
    data = item['metadata']['lockupMetadataViewModel']
    title = data['title']['content']
    parts = [part['text']['content'] for row in walk(data.get('metadata'), 'metadataRows') for line in row
             for part in line.get('metadataParts') or [] if part.get('text')]
    channel = parts[0] if parts else ''
    clock = next((badge['text'] for badge in walk(item.get('contentImage'), 'thumbnailBadgeViewModel')
                  if re.fullmatch(r'[\d:]+', badge.get('text') or '')), '')
    seconds = sum(int(n)*60**i for i, n in enumerate(reversed(clock.split(':')))) if clock else None
    if seconds and seconds > MIX_SECONDS or title in ('[Private video]', '[Deleted video]'):
        return None
    # Music videos often run longer than the song; only label-supplied "Topic" audio has the real length.
    return song_track(title, channel, seconds if channel.endswith(' - Topic') else None)


def youtube(url, order):
    address = urlsplit(url)
    query, parts = parse_qs(address.query), [p for p in address.path.split('/') if p]
    if address.hostname == 'youtu.be':
        video = parts[0] if parts else ''
    elif parts and parts[0] in ('shorts', 'live', 'embed') and len(parts) > 1:
        video = parts[1]
    else:
        video = query.get('v', [''])[0]
    playlist = query.get('list', [''])[0]
    if re.fullmatch(r'[\w-]{11}', video):
        data = embedded(fetch(f'https://www.youtube.com/watch?v={video}'), 'ytInitialPlayerResponse = ')
        details = data.get('videoDetails')
        if not details:
            raise ValueError(f'YouTube could not open {url}. The video may be private or removed.')
        return upload(details['title'], details['author'], int(details['lengthSeconds']),
                      details.get('shortDescription'), order, details['author'].endswith(' - Topic'))
    if parts[:1] != ['playlist'] or not re.fullmatch(r'[\w-]{10,}', playlist):
        raise ValueError('Use the link of a YouTube video or public playlist.')
    page = fetch(f'https://www.youtube.com/playlist?list={playlist}')
    data = embedded(page, 'ytInitialData = ')
    if 'contents' not in data:
        raise ValueError(f'YouTube could not open {url}. The playlist may be private or removed.')
    name = next(walk(data.get('metadata'), 'playlistMetadataRenderer'))['title']
    version = re.search(r'"INNERTUBE_CONTEXT_CLIENT_VERSION":"([^"]+)"', page)
    items, chunk, seen = [], data['contents'], set()
    while True:
        items += [i for i in walk(chunk, 'lockupViewModel') if i.get('contentType') == 'LOCKUP_CONTENT_TYPE_VIDEO']
        # The page also lists tokens for its own menus; only the one beside the videos loads more of them.
        token = next((t for c in walk(chunk, 'continuationItemViewModel') for t in walk(c, 'token')), None)
        if not token or token in seen or not version or len(items) >= MAX_TRACKS:
            break
        seen.add(token)
        chunk = json.loads(fetch('https://www.youtube.com/youtubei/v1/browse?prettyPrint=false', {
            'context': {'client': {'clientName': 'WEB', 'clientVersion': version[1], 'hl': 'en'}},
            'continuation': token})).get('onResponseReceivedActions')
    count = re.search(r'"([\d,]+) videos?"', json.dumps(data.get('header')))
    tracks = [entry for entry in map(youtube_entry, items) if entry]
    return clean(name), tracks, max(len(items), int(count[1].replace(',', '')) if count else 0)


def soundcloud(url, order):
    page = fetch(url.split('?')[0])
    data = {part['hydratable']: part['data'] for part in embedded(page, 'window.__sc_hydration', '[')}

    def artist(item):
        return (item.get('publisher_metadata') or {}).get('artist') or (item.get('user') or {}).get('username') or ''

    def length(item):
        return (item.get('full_duration') or item.get('duration') or 0)/1000

    if data.get('sound'):
        sound = data['sound']
        return upload(sound['title'], artist(sound), length(sound), sound.get('description'), order, True)
    if not data.get('playlist'):
        raise ValueError('Use the link of a SoundCloud track or public playlist.')
    playlist = data['playlist']
    items = playlist['tracks'][:MAX_TRACKS]
    # The page describes only the first few tracks and lists the rest by number.
    missing = [str(int(item['id'])) for item in items if not item.get('title')]
    client = (data.get('apiClient') or {}).get('id')
    details = {}
    for start in range(0, len(missing) if client else 0, 50):
        found = json.loads(fetch(f'https://api-v2.soundcloud.com/tracks?client_id={client}&ids='
                                 + ','.join(missing[start:start+50])))
        details.update({item['id']: item for item in found})
    items = [item if item.get('title') else details.get(item['id']) for item in items]
    tracks = [song_track(item['title'], artist(item), length(item)) for item in items
              if item and length(item) <= MIX_SECONDS]
    return named('', playlist['title']), tracks, max(playlist.get('track_count') or 0, len(playlist['tracks']))


def apple(url, order):
    address = urlsplit(url)
    parts = [p for p in address.path.split('/') if p]
    country = parts[0] if parts and re.fullmatch(r'[a-z]{2}', parts[0]) else 'us'
    song = parse_qs(address.query).get('i', [''])[0] or (parts[-1] if 'song' in parts else '')
    if re.fullmatch(r'\d+', song):
        found = json.loads(fetch(f'https://itunes.apple.com/lookup?id={song}&country={country}'))['results']
        if not found or 'trackName' not in found[0]:
            raise ValueError(f'Apple Music could not find {url}.')
        item = found[0]
        return (named(item['artistName'], item['trackName']),
                [track(item['artistName'], item['trackName'], item.get('trackTimeMillis', 0)/1000,
                       item.get('collectionName', ''))], 1)
    if not {'album', 'playlist'} & set(parts):
        raise ValueError('Use the link of an Apple Music song, album or public playlist.')
    data = embedded(fetch('https://music.apple.com'+address.path), 'id="serialized-server-data"')
    sections = data['data'][0]['data']['sections']
    header = next(s for s in sections if s.get('itemKind') == 'containerDetailHeaderLockup')['items'][0]
    items = [item for s in sections if s.get('itemKind') == 'trackLockup' for item in s['items']]
    owner, album = next((clean(l['title']) for l in header.get('subtitleLinks') or []), ''), 'album' in parts
    tracks = [track(item.get('artistName') or owner, item['title'], (item.get('duration') or 0)/1000,
                    header['title'] if album else '') for item in items]
    return named(owner if album else '', header['title']), tracks, max(header.get('trackCount') or 0, len(items))


def deezer(url, order):
    match = re.search(r'/(track|album|playlist)/(\d+)', urlsplit(url).path)
    if not match:
        raise ValueError('Use the link of a Deezer track, album or public playlist.')
    kind, key = match.groups()

    def api(path):
        data = json.loads(fetch('https://api.deezer.com/'+path))
        if 'error' in data:
            raise ValueError(f'Deezer could not open {url}. It may be private or removed.')
        return data

    info = api(f'{kind}/{key}')
    if kind == 'track':
        return named(info['artist']['name'], info['title']), [
            track(info['artist']['name'], info['title'], info['duration'], info['album']['title'])], 1
    items = api(f'{kind}/{key}/tracks?limit={MAX_TRACKS}')['data']
    tracks = [track(item['artist']['name'], item['title'], item['duration'], info['title'] if kind == 'album' else '')
              for item in items]
    return named(info['artist']['name'] if kind == 'album' else '', info['title']), tracks, max(info['nb_tracks'], len(items))


def bandcamp(url, order):
    address = urlsplit(url)
    if address.hostname == 'bandcamp.com' or not re.fullmatch(r'/(?:album|track)/[^/]+/?', address.path):
        raise ValueError('Use the link of a Bandcamp album or track page. Playlists, wishlists and '
                         'artist pages are not supported.')
    match = re.search(r'\sdata-tralbum=(["\'])(.*?)\1', fetch(url.split('?')[0]), re.S)
    if not match:
        raise Unreadable
    data = json.loads(html.unescape(match[2]))
    release, owner = clean(data['current']['title']), clean(data.get('artist'))
    various = owner.casefold() in ('various', 'various artists', 'va', 'v/a')
    tracks = []
    for item in data['trackinfo']:
        title, artist = clean(item['title']), clean(item.get('artist'))
        if artist and title.casefold().startswith(artist.casefold()+' - '):
            title = title[len(artist)+3:]
        elif not artist and various:
            artist, title = split_pair(title) or ('', title)
        tracks.append(track(artist or owner, title, item.get('duration'),
                            release if data.get('item_type') == 'album' else ''))
    return named(owner, release), tracks, len(tracks)


READERS = {'spotify': spotify, 'youtube': youtube, 'soundcloud': soundcloud, 'apple': apple,
           'deezer': deezer, 'bandcamp': bandcamp}


def read(link, order):
    service, url = link
    try:
        address = fetch(url, final_url=True) if urlsplit(url).hostname in SHORT_LINKS else url
        name, tracks, total = READERS[service](address, order)
    except (Unreadable, KeyError, IndexError, TypeError, AttributeError, StopIteration, json.JSONDecodeError):
        name, tracks, total = '', [], 0
    # Rows without both names cannot be searched; the count in the import name shows they were left out.
    tracks = [dict(t, SourceURL=url) for t in tracks if t['Artist'] and t['Title']]
    if not tracks:
        raise ValueError(f'No tracks could be read from {url}. It may be empty or private, or the site has changed.')
    return name or 'Imported link', tracks, total


def tracklist(links, order='artist-title'):
    """Return CSV text and an import name for the links, in the order they were pasted."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda link: read(link, order), links))
    tracks = [t for _, found, _ in results for t in found]
    total = sum(count for _, _, count in results)
    name = results[0][0] + (f' + {len(results)-1} more' if len(results) > 1 else '')
    tracks = tracks[:MAX_TRACKS]
    if len(tracks) < total:
        name += f' ({len(tracks)} of {total} tracks)'
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(tracks)
    return output.getvalue(), name
