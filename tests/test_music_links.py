import csv
import html
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crate_backend as crate
import music_links as links


class LinkTests(unittest.TestCase):
    def read(self, text, pages, order='artist-title'):
        """Import links with canned pages, matched by URL fragment; returns rows and import name."""
        self.requests = []

        def fetch(url, body=None, final_url=False):
            self.requests.append((url, body))
            key = next(k for k in pages if k in url)
            page = pages[key].pop(0) if isinstance(pages[key], list) else pages[key]
            return page if isinstance(page, str) else json.dumps(page)
        with patch.object(links, 'fetch', fetch):
            text, name = links.tracklist(links.find_links(text), order)
        return list(csv.DictReader(io.StringIO(text))), name

    def brief(self, rows):
        return [(r['Artist'], r['Title'], r['Length']) for r in rows]

    def test_only_link_lists_are_recognized(self):
        found = links.find_links('open.spotify.com/track/1?si=x\r\n\nhttp://a.bandcamp.com/album/one\n'
                                 'https://youtu.be/abc https://music.example.com/album/three\nhttps://youtu.be/abc')
        self.assertEqual(found, [('spotify', 'https://open.spotify.com/track/1?si=x'), ('bandcamp', 'https://a.bandcamp.com/album/one'),
                                 ('youtube', 'https://youtu.be/abc'), ('bandcamp', 'https://music.example.com/album/three')])
        for text in ('Artist,Title\nA,B', 'A - B https://youtu.be/abc', 'https://youtu.be/abc\nA - B',
                     'https://[bad', '', 'file:///album/x', 'Track.One'):
            self.assertEqual(links.find_links(text), [], text)
        with self.assertRaisesRegex(ValueError, 'cannot read links from beatport.com'):
            links.find_links('https://www.beatport.com/release/x/1')
        with self.assertRaisesRegex(ValueError, 'up to 20'):
            links.find_links('\n'.join(f'https://youtu.be/{n}' for n in range(21)))

    def spotify_page(self, entity):
        return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": entity}})}</script>'

    def test_spotify_main_artist_and_partial_playlist(self):
        item = {'title': 'Song, One', 'subtitle': 'Tyler, The Creator,\u00a0Guest', 'duration': 60400, 'entityType': 'track'}
        entity = {'state': {'data': {'entity': {'title': 'Big', 'subtitle': 'Someone', 'trackList': [item]*100}}}}
        rows, name = self.read('https://open.spotify.com/intl-de/playlist/'+'a'*22+'?si=1', {
            '/embed/': self.spotify_page(entity), '/playlist/': '<meta name="music:song_count" content="150"/>'})
        self.assertEqual(self.brief(rows[:1]), [('Tyler, The Creator', 'Song, One', '60')])
        self.assertEqual(rows[0]['Artists'], 'Tyler, The Creator, Guest')
        self.assertEqual(name, 'Big (100 of 150 tracks)')
        with self.assertRaisesRegex(ValueError, 'private or removed'):
            self.read('https://open.spotify.com/album/'+'a'*22, {'': self.spotify_page({'status': 404})})
        with self.assertRaisesRegex(ValueError, 'track, album or public playlist'):
            self.read('https://open.spotify.com/artist/'+'a'*22, {})

    def video(self, title, seconds, description='', author='Channel'):
        return 'var ytInitialPlayerResponse = ' + json.dumps({'videoDetails': {
            'title': title, 'author': author, 'lengthSeconds': str(seconds), 'shortDescription': description}}) + ';var x'

    def test_youtube_songs(self):
        url = 'https://www.youtube.com/watch?v=abcdefghijk&list=RDx'
        for title, author, expected in (
                ('A - B (Official Video) [4K Remaster]', 'x', ('A', 'B', '')),
                ('A – B (Extended Mix)', 'x', ('A', 'B (Extended Mix)', '')),
                ('B (Remastered)', 'A - Topic', ('A', 'B (Remastered)', '200'))):
            rows, _ = self.read(url, {'': self.video(title, 200, author=author)})
            self.assertEqual(self.brief(rows), [expected])
        self.assertEqual(self.requests[0][0], 'https://www.youtube.com/watch?v=abcdefghijk')

    def test_mix_description_uses_text_order_and_counts_unknown_tracks(self):
        text = 'Follow me at 10\n0:00 Intro\n[04:20] 1. One - Two\n1:02:03 - 1:05:00 Three – Four (X Remix)\nFive - Six 1:10:00\n1:20:00 ID - ID'
        url = 'https://youtu.be/abcdefghijk'
        rows, name = self.read(url, {'': self.video('Set', 5000, text)}, 'title-artist')
        self.assertEqual([(r['Artist'], r['Title'], r['SetStart'], r['Length']) for r in rows],
                         [('Two', 'One', '04:20', ''), ('Four (X Remix)', 'Three', '1:02:03', ''), ('Six', 'Five', '1:10:00', '')])
        self.assertEqual(name, 'Set (3 of 5 tracks)')
        with self.assertRaisesRegex(ValueError, 'long mix'):
            self.read(url, {'': self.video('A - Set', 5000, 'Recorded 10:30 live')})

    def test_youtube_playlist_loads_every_page(self):
        def entry(title, clock='3:00', channel='A - Topic'):
            return {'lockupViewModel': {'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                'contentImage': {'thumbnailBadgeViewModel': {'text': clock}},
                'metadata': {'lockupMetadataViewModel': {'title': {'content': title}, 'metadata': {
                    'metadataRows': [{'metadataParts': [{'text': {'content': channel}}]}]}}}}}
        more = {'continuationItemViewModel': {'x': {'token': 'next'}}}
        first = {'contents': [entry('One'), entry('[Private video]'), more], 'header': {'t': '4 videos'},
                 'metadata': {'playlistMetadataRenderer': {'title': 'List'}}}
        rows, name = self.read('https://music.youtube.com/playlist?list=PL12345678901', {
            '/playlist': '"INNERTUBE_CONTEXT_CLIENT_VERSION":"2.1" var ytInitialData = '+json.dumps(first)+';</script>',
            '/browse': {'onResponseReceivedActions': [entry('B - Two', channel='x'), entry('Mix', '1:30:00')]}})
        self.assertEqual(self.brief(rows), [('A', 'One', '180'), ('B', 'Two', '')])
        self.assertEqual(name, 'List (2 of 4 tracks)')
        self.assertEqual(self.requests[1][1]['continuation'], 'next')

    def test_soundcloud_playlist_fills_in_missing_tracks_in_order(self):
        def sound(number, title):
            return {'id': number, 'title': title, 'full_duration': 90000, 'user': {'username': 'Uploader'}}
        data = [{'hydratable': 'apiClient', 'data': {'id': 'key'}}, {'hydratable': 'playlist', 'data': {
            'title': 'Set', 'track_count': 4, 'tracks': [sound(1, 'One'), {'id': 2}, {'id': 3}, {'id': 4}]}}]
        rows, name = self.read('https://soundcloud.com/a/sets/b?si=1', {
            'soundcloud.com/a/': 'window.__sc_hydration = '+json.dumps(data)+';', 'api-v2': [[sound(3, 'Three'), sound(2, 'X - Two')]]})
        self.assertEqual(self.brief(rows), [('Uploader', 'One', '90'), ('X', 'Two', '90'), ('Uploader', 'Three', '90')])
        self.assertEqual(name, 'Set (3 of 4 tracks)')

    def test_apple_and_deezer(self):
        section = {'data': [{'data': {'sections': [
            {'itemKind': 'containerDetailHeaderLockup', 'items': [{'title': 'Rec', 'trackCount': 1, 'subtitleLinks': [{'title': 'Owner'}]}]},
            {'itemKind': 'trackLockup', 'items': [{'title': 'One', 'artistName': None, 'duration': 61000}]}]}}]}
        rows, name = self.read('https://music.apple.com/hu/album/rec/12', {'': '<script id="serialized-server-data">'+json.dumps(section)})
        self.assertEqual((self.brief(rows), rows[0]['Album'], name), ([('Owner', 'One', '61')], 'Rec', 'Owner - Rec'))
        rows, _ = self.read('https://music.apple.com/hu/album/rec/12?i=34', {
            'lookup?id=34&country=hu': {'results': [{'artistName': 'A', 'trackName': 'B', 'trackTimeMillis': 1000}]}})
        self.assertEqual(self.brief(rows), [('A', 'B', '1')])
        rows, name = self.read('https://www.deezer.com/en/playlist/7', {
            '/tracks': {'data': [{'title': 'B', 'duration': 5, 'artist': {'name': 'A'}}]}, 'playlist/7': {'title': 'P', 'nb_tracks': 1}})
        self.assertEqual((self.brief(rows), name), ([('A', 'B', '5')], 'P'))
        with self.assertRaisesRegex(ValueError, 'Deezer could not open'):
            self.read('https://www.deezer.com/album/7', {'': {'error': {'code': 800}}})

    def bandcamp_page(self, tracks, artist='Example Artist'):
        data = {'artist': artist, 'item_type': 'album', 'current': {'title': 'Night "Drive" & More'}, 'trackinfo': tracks}
        return f'<script data-tralbum="{html.escape(json.dumps(data))}" data-other="x"></script>'

    def test_bandcamp(self):
        url = 'https://a.bandcamp.com/album/one'
        rows, name = self.read(url, {'': self.bandcamp_page([{'title': 'One, Two', 'artist': None, 'duration': 111.4},
                                                             {'title': 'Guest - Three', 'artist': 'Guest', 'duration': 0.0}])})
        self.assertEqual(self.brief(rows), [('Example Artist', 'One, Two', '111'), ('Guest', 'Three', '')])
        self.assertEqual(name, 'Example Artist - Night "Drive" & More')
        rows, _ = self.read(url, {'': self.bandcamp_page([{'title': 'A - B - C', 'duration': 5}], 'Various Artists')})
        self.assertEqual(self.brief(rows), [('A', 'B - C', '5')])
        for link in ('https://bandcamp.com/fan/playlist/x', 'https://a.bandcamp.com/music'):
            with self.assertRaisesRegex(ValueError, 'album or track page'):
                self.read(link, {})

    def test_changed_pages_give_a_clear_error(self):
        for url in ('https://open.spotify.com/album/'+'a'*22, 'https://youtu.be/abcdefghijk', 'https://soundcloud.com/a/b',
                    'https://music.apple.com/us/album/x/1', 'https://a.bandcamp.com/album/x', 'https://deezer.com/album/1'):
            for page in ('<html>Challenge</html>', '{}', 'var ytInitialPlayerResponse = {"videoDetails": {"title": 1}}'):
                with self.assertRaises(ValueError) as caught:
                    self.read(url, {'': page})
                self.assertNotIsInstance(caught.exception, (json.JSONDecodeError, links.Unreadable))

    def test_fetch_errors(self):
        for code, output, expected in ((0, b'a\nb\n200 https://x/', None), (0, b'gone\n404 https://x/', 'HTTP 404'),
                                       (28, b'\n000 ', 'too long'), (6, b'\n000 ', 'internet')):
            with patch.object(links.subprocess, 'run', return_value=subprocess.CompletedProcess([], code, output, b'')):
                if expected:
                    with self.assertRaisesRegex(ValueError, expected):
                        links.fetch('https://x/')
                else:
                    self.assertEqual(links.fetch('https://x/'), 'a\nb')
                    self.assertEqual(links.fetch('https://x/', final_url=True), 'https://x/')

    def test_links_become_a_normal_job(self):
        page = self.bandcamp_page([{'title': 'One', 'duration': 60}])
        url = 'https://a.bandcamp.com/album/one'
        with tempfile.TemporaryDirectory() as temp, patch.object(links, 'fetch', return_value=page):
            job = crate.create_job(Path(temp), url, 'New set', 'title-artist', 320)
            self.assertEqual((job['tracks'][0]['artist'], job['tracks'][0]['length'], job['source']), ('Example Artist', 60.0, url))
            self.assertEqual(job['name'], 'Example Artist - Night "Drive" & More')
            self.assertEqual(crate.create_job(Path(temp), url, 'Friday', 'title-artist', 320)['name'], 'Friday')


if __name__ == '__main__':
    unittest.main()
