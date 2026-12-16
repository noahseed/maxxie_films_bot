"""Recherche TMDB et téléchargement borné des jaquettes JPEG."""
from difflib import SequenceMatcher
import hashlib
import http.client
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlencode

from search import words
from telegram_api import connect_ipv4

MAX_POSTER_BYTES = 5_000_000


class PosterError(Exception):
    def __init__(self, code=0):
        self.code = code
        super().__init__(f'Jaquette indisponible (code {code})')


def movie_query(title):
    cleaned = re.sub(r'(?i)\.(mp4|mkv|avi)$', '', title).replace('.', ' ').replace('_', ' ')
    years = list(re.finditer(r'\b(?:19|20)\d{2}\b', cleaned))
    year = ''
    if years and cleaned[:years[-1].start()].strip(' -[('):
        match = years[-1]
        year, cleaned = match.group(), cleaned[:match.start()]
    cleaned = re.split(r'(?i)\b(?:2160p|1080p|720p|4k|vf|vff|vfi|vostfr|multi|bluray|brrip|webrip|web[ -]?dl|x26[45]|h26[45])\b', cleaned)[0]
    return cleaned.strip(' -[()]'), year


def matches_year(film, year, allow_adjacent_year):
    release_year = str(film.get('release_date', ''))[:4]
    return not year or release_year == year or (
        allow_adjacent_year and re.fullmatch(r'[0-9]{4}', release_year) is not None
        and abs(int(release_year) - int(year)) == 1
    )


def select_movie(results, query, year, require_poster=True, allow_adjacent_year=False):
    expected = ' '.join(words(query))
    candidates = {}
    for film in results:
        if not isinstance(film, dict) or not isinstance(film.get('id'), int) or film['id'] <= 0:
            continue
        if not matches_year(film, year, allow_adjacent_year):
            continue
        score = max((SequenceMatcher(None, expected, ' '.join(words(film.get(key) or '')),
                                     autojunk=False).ratio() for key in ('title', 'original_title')), default=0)
        if score >= (1 if allow_adjacent_year else 0.93):
            previous = candidates.get(film['id'])
            if previous is None or score > previous[0]:
                candidates[film['id']] = (score, film)
    ranked = sorted(candidates.values(), key=lambda item: item[0], reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.03):
        return None
    film = ranked[0][1]
    if require_poster and not re.fullmatch(r'/[A-Za-z0-9_-]+\.jpg', film.get('poster_path') or ''):
        return None
    return film


class TMDBPosters:
    def __init__(self, token, directory):
        if not token or any(c.isspace() for c in token):
            raise ValueError('Jeton TMDB invalide')
        self._token, self.directory = token, Path(directory)

    def _get(self, host, path, image=False):
        connection = http.client.HTTPSConnection(host, timeout=3)
        connection._create_connection = connect_ipv4
        headers = {'Accept': 'image/jpeg' if image else 'application/json'}
        if not image:
            headers['Authorization'] = 'Bearer ' + self._token
        try:
            connection.connect()
            connection.sock.settimeout(8)
            connection.request('GET', path, headers=headers)
            response = connection.getresponse()
            maximum = MAX_POSTER_BYTES if image else 1_000_000
            body = response.read(maximum + 1)
            if response.status != 200:
                raise PosterError(response.status)
            if len(body) > maximum or (image and (not body.startswith(b'\xff\xd8\xff') or
                    response.getheader('Content-Type', '').split(';')[0] != 'image/jpeg')):
                raise PosterError()
            return body
        except (OSError, http.client.HTTPException):
            raise PosterError() from None
        finally:
            connection.close()

    def match_runtime(self, results, query, year, duration):
        expected = words(query)
        ids = {
            film['id'] for film in results
            if isinstance(film, dict) and type(film.get('id')) is int and film['id'] > 0
            and matches_year(film, year, allow_adjacent_year=True)
            and any(words(film.get(key) or '') == expected for key in ('title', 'original_title'))
        }
        if not 2 <= len(ids) <= 5:
            return None
        matching = []
        for movie_id in sorted(ids):
            movie = self.details(movie_id)
            runtime = movie.get('runtime')
            # Telegram fournit des secondes, TMDB des minutes.
            if type(runtime) is int and runtime > 0 and abs(runtime * 60 - duration) <= 180:
                matching.append(movie)
        return matching[0] if len(matching) == 1 else None

    def lookup(self, title, require_poster=False, duration=None):
        query, year = movie_query(title)
        if not query:
            return None
        params = {'query': query, 'language': 'fr-FR', 'include_adult': 'false'}
        if year:
            params['primary_release_year'] = year
        try:
            result = json.loads(self._get('api.themoviedb.org', '/3/search/movie?' + urlencode(params)))
            movie = select_movie(result.get('results', []), query, year, require_poster=False)
            if not movie and year:
                # La première en festival et la sortie publique peuvent tomber
                # sur deux années différentes. « year » couvre les dates locales.
                del params['primary_release_year']
                params['year'] = year
                alternate = json.loads(self._get('api.themoviedb.org', '/3/search/movie?' + urlencode(params)))
                results = result.get('results', []) + alternate.get('results', [])
                if not alternate.get('results'):
                    del params['year']
                    alternate = json.loads(self._get('api.themoviedb.org', '/3/search/movie?' + urlencode(params)))
                    results += alternate.get('results', [])
                if result.get('total_pages', 1) <= 1 and alternate.get('total_pages', 1) <= 1:
                    movie = select_movie(results, query, year, require_poster=False, allow_adjacent_year=True)
                    if not movie and type(duration) is int and duration > 0:
                        movie = self.match_runtime(results, query, year, duration)
        except (ValueError, AttributeError, TypeError):
            raise PosterError() from None
        if movie and require_poster and not re.fullmatch(r'/[A-Za-z0-9_-]+\.jpg', movie.get('poster_path') or ''):
            return None
        return movie

    def synopsis(self, title, duration=None):
        movie = self.lookup(title, duration=duration)
        if not movie:
            return None
        overview = movie.get('overview')
        if isinstance(overview, str) and overview.strip():
            return {'id': movie['id'], 'overview': overview.strip()}
        return self.synopsis_exact(movie['id'])

    def download(self, title, duration=None):
        movie = self.lookup(title, require_poster=True, duration=duration)
        if not movie:
            return None
        return self.download_movie(movie)

    def download_movie(self, movie):
        if not re.fullmatch(r'/[A-Za-z0-9_-]+\.jpg', movie.get("poster_path") or ""):
            return None
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        image_path = movie['poster_path']
        digest = hashlib.sha256(image_path.encode()).hexdigest()[:16]
        target = self.directory / f'{movie["id"]}-{digest}.jpg'
        valid_cache = target.is_file() and 0 < target.stat().st_size <= MAX_POSTER_BYTES
        if valid_cache:
            with target.open('rb') as stream:
                valid_cache = stream.read(3) == b'\xff\xd8\xff'
        if not valid_cache:
            body = self._get('image.tmdb.org', '/t/p/w500' + image_path, image=True)
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix='.poster-', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(body)
            try:
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        for old in sorted(self.directory.glob('*.jpg'), key=lambda path: path.stat().st_mtime, reverse=True)[500:]:
            if old != target:
                old.unlink()
        return {'path': target, 'title': movie.get('title') or '', 'id': movie['id']}

    def details(self, movie_id):
        if type(movie_id) is not int or movie_id <= 0:
            raise ValueError('Identifiant TMDB invalide')
        movie = json.loads(self._get('api.themoviedb.org', f'/3/movie/{movie_id}?language=fr-FR'))
        if movie.get('id') != movie_id:
            raise PosterError()
        return movie

    def resolve(self, reference):
        imdb = re.fullmatch(r'https://(?:www\.)?imdb\.com/(?:fr/)?title/(tt[0-9]+)/?', reference.strip())
        tmdb = re.fullmatch(r'https://(?:www\.)?themoviedb\.org/movie/([0-9]+)(?:-[^/?#]+)?/?', reference.strip())
        if imdb:
            results = json.loads(self._get('api.themoviedb.org', '/3/find/' + imdb[1] + '?external_source=imdb_id&language=fr-FR')).get('movie_results', [])
            if len(results) != 1:
                return None
            return self.details(results[0]['id'])
        if tmdb:
            return self.details(int(tmdb[1]))
        raise ValueError('Envoie un lien IMDb ou TMDB de film.')

    def bundle(self, title, movie_id=None, duration=None):
        movie = self.details(movie_id) if movie_id else self.lookup(title, duration=duration)
        if not movie:
            return None
        if not movie_id and 'runtime' not in movie:
            movie = self.details(movie['id'])
        poster = self.download_movie(movie)
        return {'tmdb_id': movie['id'], 'imdb_id': movie.get('imdb_id') or '',
                'year': (movie.get('release_date') or '')[:4],
                'genres': [genre['name'] for genre in movie.get('genres', [])],
                'overview': movie.get('overview') or '', 'resolved_title': movie.get('title') or title,
                'poster_file': str(poster['path']) if poster else ''}

    def download_exact(self, movie_id):
        return self.download_movie(self.details(movie_id))

    def synopsis_exact(self, movie_id):
        movie = self.details(movie_id)
        overview = movie.get('overview') or ''
        return {'id': movie_id, 'overview': overview.strip()} if overview.strip() else None
