from pydantic import SecretStr
import httpx
import pytest

from xray.api.schemas import CastMember, MediaPayload
from xray.config import Settings
from xray.metadata.providers import (
    CompositeMetadataProvider,
    PersonMetadata,
    TmdbMetadataProvider,
    TvmazeMetadataProvider,
    episode_identity,
)


def settings(tmp_path, *, tmdb_token=None, max_cast=80):
    return Settings(
        path_maps=[{"kodi_prefix": "nfs://nas/media/", "backend_prefix": tmp_path}],
        api_token=SecretStr("a" * 24),
        tmdb_token=SecretStr(tmdb_token) if tmdb_token else None,
        metadata={"tvmaze_enabled": True, "max_cast": max_cast},
    )


def test_tvmaze_title_from_raw_episode_filename():
    media = MediaPayload(
        file=(
            "nfs://nas/media/The.Americans.S01.1080p/"
            "The.Americans.S01E02.1080p.BluRay.mkv"
        ),
        media_type="video",
    )
    assert TvmazeMetadataProvider.search_title(media) == "The Americans"


def test_tvmaze_does_not_guess_non_episode_filename():
    media = MediaPayload(file="nfs://nas/media/random-video.mkv", media_type="video")
    assert TvmazeMetadataProvider.search_title(media) is None


def test_episode_identity_strips_release_year_from_game_of_thrones_filename():
    media = MediaPayload(
        file=(
            "nfs://nas/media/Game of Thrones Complete 4K Collection/"
            "Game of Thrones (2011) - S01E01 - Winter Is Coming.mkv"
        ),
        media_type="unknown",
        season=-1,
        episode=-1,
    )

    assert episode_identity(media) == episode_identity(
        MediaPayload(file=media.file, title="Game of Thrones (2011) - S01E01")
    )
    identity = episode_identity(media)
    assert identity is not None
    assert (identity.title, identity.year, identity.season, identity.episode) == (
        "Game of Thrones",
        2011,
        1,
        1,
    )


def test_episode_identity_strips_dot_delimited_release_year():
    media = MediaPayload(
        file=(
            "nfs://nas/media/Rome.2005.S01.1080p/"
            "Rome.2005.S01E02.How.Titus.Pullo.Brought.Down.the.Republic.mkv"
        ),
        media_type="unknown",
    )

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.year, identity.season, identity.episode) == (
        "Rome",
        2005,
        1,
        2,
    )


def test_episode_identity_preserves_show_whose_title_is_a_year():
    media = MediaPayload(file="nfs://nas/media/1923.S01E02.Natures.Empty.Throne.mkv")

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.year, identity.season, identity.episode) == (
        "1923",
        None,
        1,
        2,
    )


def test_episode_identity_supports_scrubs_latin_x_numbering():
    media = MediaPayload(file="nfs://nas/media/Scrubs/Season 1/Scrubs 1x04 My Old Lady.avi")

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.season, identity.episode) == ("Scrubs", 1, 4)


def test_episode_identity_supports_scrubs_cyrillic_x_numbering():
    media = MediaPayload(
        file="nfs://nas/media/Scrubs/Season 3/Scrubs 3х14 My Screwup.avi"
    )

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.season, identity.episode) == ("Scrubs", 3, 14)


def test_episode_identity_uses_show_parent_when_filename_starts_with_sxe():
    media = MediaPayload(
        file="nfs://nas/media/South Park/Season 01/S01E02 - Weight Gain 4000.mkv"
    )

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.season, identity.episode) == ("South Park", 1, 2)


def test_episode_identity_uses_release_parent_when_filename_starts_with_sxe():
    media = MediaPayload(
        file=(
            "nfs://nas/media/Desperate Housewives Collection/"
            "Desperate.Housewives.S05.1080p.WEB-DL/S05E19.Look Into Their Eyes.mkv"
        )
    )

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.season, identity.episode) == (
        "Desperate Housewives",
        5,
        19,
    )


def test_episode_identity_combines_episode_only_filename_with_season_directory():
    media = MediaPayload(
        file=(
            "nfs://nas/media/Westworld (2016-2022) BDRip-AVC/"
            "Season 01/E10. The Bicameral Mind.mkv"
        )
    )

    identity = episode_identity(media)

    assert identity is not None
    assert (identity.title, identity.year, identity.season, identity.episode) == (
        "Westworld",
        2016,
        1,
        10,
    )


def test_tmdb_searches_show_then_uses_episode_credits(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        if path == "/search/tv":
            return {
                "results": [
                    {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
                ]
            }
        assert path == "/tv/1399/season/1/episode/1/credits"
        return {
            "cast": [
                {
                    "id": 1223786,
                    "name": "Emilia Clarke",
                    "character": "Daenerys Targaryen",
                    "profile_path": "/emilia.jpg",
                }
            ]
        }

    monkeypatch.setattr(provider, "_get", fake_get)
    people = provider.get_cast(
        MediaPayload(
            file="nfs://nas/media/Game of Thrones (2011) - S01E01 - Winter Is Coming.mkv"
        )
    )

    assert calls == [
        (
            "/search/tv",
            {"query": "Game of Thrones", "include_adult": "false", "first_air_date_year": 2011},
        ),
        ("/tv/1399/season/1/episode/1/credits", None),
    ]
    assert people == [
        PersonMetadata(
            external_id="tmdb:1223786",
            name="Emilia Clarke",
            roles=["Daenerys Targaryen"],
            image_urls=["https://image.tmdb.org/t/p/w300/emilia.jpg"],
        )
    ]


@pytest.mark.parametrize(("first", "second", "searches"), [
    (
        MediaPayload(show="The Office", season=1, episode=1, year=2001),
        MediaPayload(show="The Office", season=1, episode=1, year=2005),
        [("The Office", 2001), ("The Office", 2005)],
    ),
    (
        MediaPayload(file="smb://nas/tv/First.Show.S01E01.mkv"),
        MediaPayload(file="smb://nas/tv/Second.Show.S01E01.mkv"),
        [("First Show", None), ("Second Show", None)],
    ),
])
def test_tmdb_credits_cache_separates_resolved_episode_identities(tmp_path, monkeypatch, first, second, searches):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        if path == "/search/tv":
            calls.append((params["query"], params.get("first_air_date_year")))
            return {"results": [{"id": len(calls), "name": params["query"]}]}
        return {"cast": [{"id": int(path.split("/")[2]), "name": "Actor"}]}

    monkeypatch.setattr(provider, "_get", fake_get)
    assert provider.get_cast(first)[0].external_id == "tmdb:1"
    assert provider.get_cast(second)[0].external_id == "tmdb:2"
    assert provider.get_cast(first)[0].external_id == "tmdb:1"
    assert calls == searches


def test_tmdb_credits_cache_reuses_identity_from_different_media_locations(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        if path == "/search/tv":
            return {"results": [{"id": 1, "name": "Example"}]}
        return {"cast": [{"id": 2, "name": "Actor"}], "crew": [{"id": 3, "name": "Director", "job": "Director"}]}

    monkeypatch.setattr(provider, "_get", fake_get)
    media = MediaPayload(file="https://user:password@mirror.invalid/private/Example.S02E03.mkv?sig=secret")
    same_episode = MediaPayload(show="Example", season=2, episode=3)
    assert provider.get_cast(media)[0].external_id == "tmdb:2"
    assert provider.get_crew(same_episode)[0]["id"] == "tmdb:3"
    assert calls == ["/search/tv", "/tv/1/season/2/episode/3/credits"]


def test_tmdb_aggregate_credits_tolerate_malformed_roles_and_keep_fallback_cast(tmp_path, monkeypatch):
    provider = CompositeMetadataProvider(settings(tmp_path, tmdb_token="token"))
    aggregate_cast = [
        {"id": 1, "name": "First", "roles": [], "total_episode_count": 2},
        {"id": 2, "name": "Second", "roles": None, "total_episode_count": 1},
        {"id": 3, "name": "Third", "roles": [None, "bad", {}, {"character": "Valid"}]},
        {"id": 4, "name": "Fourth", "roles": {"character": "Wrong shape"}},
        {"id": 5, "name": "Fifth", "character": "Direct", "roles": [{"character": "Secondary"}]},
        None,
    ]

    def fake_get(path, params=None):
        if path == "/tv/10/aggregate_credits":
            return {"cast": aggregate_cast}
        if path in {"/person/2", "/person/3", "/person/4", "/person/5"}:
            return {"also_known_as": []}
        assert path == "/tv/10/credits"
        return {"cast": [{"id": 1, "name": "First", "roles": []}]}

    monkeypatch.setattr(provider.tmdb, "_get", fake_get)
    monkeypatch.setattr(provider.tvmaze, "get_cast", lambda media: [])
    media = MediaPayload(
        media_type="episode", show_unique_ids={"tmdb": "10"},
        cast=[CastMember(name="First", roles=["Kodi role"]), CastMember(name="Kodi-only")],
    )

    assert [(p.name, p.roles) for p in provider.series_cast(media)] == [
        ("First", []), ("Second", []), ("Third", ["Valid"]), ("Fourth", []), ("Fifth", ["Direct"]),
    ]
    assert [(p.name, p.roles) for p in provider.get_cast(media)] == [
        ("First", ["Kodi role"]), ("Kodi-only", []),
    ]


def test_tvmaze_combines_main_and_episode_guest_cast_and_both_portraits(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))
    calls = []

    def cast_item(person_id, actor, role, suffix):
        return {
            "person": {
                "id": person_id,
                "name": actor,
                "image": {"original": f"https://images.example/{suffix}-actor.jpg"},
            },
            "character": {
                "name": role,
                "image": {"original": f"https://images.example/{suffix}-character.jpg"},
            },
        }

    def fake_get(path, params=None):
        calls.append((path, params))
        return {
            "/search/shows": [{"show": {"id": 82, "name": "Game of Thrones"}}],
            "/shows/82/cast": [cast_item(1, "Emilia Clarke", "Daenerys Targaryen", "emilia")],
            "/shows/82/episodebynumber": {"id": 4952},
            "/episodes/4952/guestcast": [cast_item(2, "Guest Actor", "Guest Role", "guest")],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    people = provider.get_cast(
        MediaPayload(file="nfs://nas/media/Game of Thrones (2011) - S01E01 - Winter Is Coming.mkv")
    )

    assert calls == [
        ("/search/shows", {"q": "Game of Thrones"}),
        ("/shows/82/cast", None),
        ("/shows/82/episodebynumber", {"season": "1", "number": "1"}),
        ("/episodes/4952/guestcast", None),
    ]
    assert [(person.name, person.roles) for person in people] == [
        ("Emilia Clarke", ["Daenerys Targaryen"]),
        ("Guest Actor", ["Guest Role"]),
    ]
    assert people[0].image_urls == ["https://images.example/emilia-actor.jpg"]
    assert people[0].role_image_urls == ["https://images.example/emilia-character.jpg"]  # never the actor's photo


def test_tvmaze_photo_of_a_role_with_several_actors_is_nobodys_photo(tmp_path):
    # The Crown: Claire Foy, Olivia Colman and Imelda Staunton play one character, with Foy's photo.
    def credit(person_id, role, photo):
        return {"person": {"id": person_id, "name": f"Actor {person_id}",
                           "image": {"original": f"https://images.example/{person_id}.jpg"}},
                "character": {"name": role, "image": {"original": photo} if photo else None}}

    queen, anne = "https://images.example/queen.jpg", "https://images.example/anne.jpg"
    people = TvmazeMetadataProvider(settings(tmp_path))._people_from_cast([
        credit(1, "Queen", queen), credit(2, "Queen", queen), credit(3, "Anne", anne),
        credit(3, "Anne", anne), credit(4, "Page", None), credit(5, "Guard", None),
    ])

    assert [person.image_urls for person in people] == [[f"https://images.example/{n}.jpg"] for n in range(1, 6)]
    assert [person.role_image_urls for person in people] == [[], [], [anne], [], []]
    assert [person.roles for person in people] == [["Queen"], ["Queen"], ["Anne"], ["Page"], ["Guard"]]

    def medium(person_id, photo):
        return {"person": {"id": person_id, "name": f"Actor {person_id}"}, "character": {"name": "Role", "image": {"medium": photo}}}

    people = TvmazeMetadataProvider(settings(tmp_path))._people_from_cast([
        medium(1, queen), medium(2, queen), medium(3, anne), credit(4, "Page", None), credit(5, "Guard", None)])
    assert [person.role_image_urls for person in people] == [[], [], [anne], [], []]


def test_tvmaze_prefers_original_when_exact_titles_are_duplicated(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        return {
            "/search/shows": [
                {"show": {"id": 84836, "name": "Scrubs", "premiered": "2026-02-25"}},
                {"show": {"id": 532, "name": "Scrubs", "premiered": "2001-10-02"}},
            ],
            "/shows/84836/episodebynumber": {"id": 90001, "name": "My Way Home"},
            "/shows/532/episodebynumber": {"id": 40945, "name": "My Old Lady"},
            "/shows/532/cast": [],
            "/episodes/40945/guestcast": [],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    provider.get_cast(
        MediaPayload(file="nfs://nas/media/Scrubs/Season 1/Scrubs 1x04 My Old Lady.avi")
    )

    assert calls == [
        ("/search/shows", {"q": "Scrubs"}),
        ("/shows/84836/episodebynumber", {"season": "1", "number": "4"}),
        ("/shows/532/episodebynumber", {"season": "1", "number": "4"}),
        ("/shows/532/cast", None),
        ("/episodes/40945/guestcast", None),
    ]


def test_composite_prefers_tmdb_but_merges_missing_kodi_cast(tmp_path, monkeypatch):
    provider = CompositeMetadataProvider(settings(tmp_path, tmdb_token="token"))
    media = MediaPayload(
        file="nfs://nas/media/Show.S01E01.mkv",
        cast=[
            CastMember(name="Emilia Clarke", roles=["Dany"], image_urls=["https://kodi/emilia.jpg"]),
            CastMember(name="Kodi Only", roles=["Local Role"]),
        ],
    )
    monkeypatch.setattr(
        provider.tmdb,
        "get_cast",
        lambda value: [
            PersonMetadata(
                external_id="tmdb:1",
                name="Emilia Clarke",
                roles=["Daenerys Targaryen"],
                image_urls=["https://tmdb/emilia.jpg"],
            )
        ],
    )
    monkeypatch.setattr(provider.tvmaze, "get_cast", lambda _media: [])

    people = provider.get_cast(media)

    assert [person.name for person in people] == ["Emilia Clarke", "Kodi Only"]
    assert people[0].external_id == "tmdb:1"
    assert people[0].roles == ["Daenerys Targaryen", "Dany"]
    assert people[0].image_urls == ["https://tmdb/emilia.jpg", "https://kodi/emilia.jpg"]


def test_composite_preserves_tvmaze_cast_and_enriches_alternate_names(tmp_path, monkeypatch):
    provider = CompositeMetadataProvider(settings(tmp_path, tmdb_token="token"))
    media = MediaPayload(
        file="nfs://nas/media/Trapped.S02E01.mkv", show_unique_ids={"tmdb": "64852"},
    )
    monkeypatch.setattr(provider.tmdb, "get_cast", lambda _media: [
        PersonMetadata("tmdb:55584", "Ingvar E. Sigurðsson", ["Ásgeir"], ["https://tmdb/ingvar.jpg"]),
    ])
    monkeypatch.setattr(provider.tvmaze, "get_cast", lambda _media: [
        PersonMetadata("tvmaze:107466", "Ingvar Eggert Sigurðsson", ["Ásgeir"], ["https://tvmaze/ingvar.jpg"]),
        PersonMetadata("tvmaze:231548", "Another Actor", ["Another Role"]),
    ])
    monkeypatch.setattr(provider.tmdb, "person_aliases", lambda person: (
        ("Ingvar Eggert Sigurðsson",) if person == "tmdb:55584" else ()
    ))
    monkeypatch.setattr(provider.tmdb, "reference_cast", lambda _show: [
        PersonMetadata("tmdb:123", "Another Actor", ["Another Role"], ["https://tmdb/another.jpg"]),
        PersonMetadata("tmdb:999", "Unrelated Actor", ["Later Season"], ["https://tmdb/unrelated.jpg"]),
    ])

    people = provider.get_cast(media)

    assert [person.external_id for person in people] == ["tmdb:55584", "tmdb:123"]
    assert people[0].external_aliases == ["tvmaze:107466"]
    assert people[0].image_urls == ["https://tmdb/ingvar.jpg", "https://tvmaze/ingvar.jpg"]
    assert people[1].external_aliases == ["tvmaze:231548"]


def test_composite_retains_tvmaze_if_tmdb_is_unavailable(tmp_path, monkeypatch):
    provider = CompositeMetadataProvider(settings(tmp_path, tmdb_token="token"))

    def unavailable(_media):
        raise httpx.ConnectError("TMDb unavailable")

    fallback = [PersonMetadata("tvmaze:1", "Actor", ["Role"], ["https://tvmaze/photo.jpg"])]
    monkeypatch.setattr(provider.tmdb, "get_cast", unavailable)
    monkeypatch.setattr(provider.tvmaze, "get_cast", lambda _media: fallback)

    assert provider.get_cast(MediaPayload(file="nfs://nas/media/Show.S01E01.mkv")) == fallback


def test_tvmaze_matches_alternative_title_and_year_before_exact_wrong_year(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        return {
            "/search/shows": [
                {"show": {"id": 9940, "name": "Trapped", "premiered": "2008-11-30"}},
                {"show": {"id": 10363, "name": "Ófærð", "premiered": "2015-12-27"}},
            ],
            "/shows/10363/akas": [{"name": "Trapped"}],
            "/shows/10363/cast": [
                {"person": {"id": 756, "name": "Ólafur Darri Ólafsson"},
                 "character": {"name": "Andri Olafsson"}},
            ],
            "/shows/10363/episodebynumber": {"id": 537146},
            "/episodes/537146/guestcast": [],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    people = provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", show="Trapped", year=2015,
    ))

    assert [person.name for person in people] == ["Ólafur Darri Ólafsson"]
    assert "/shows/9940/cast" not in calls


def test_tvmaze_does_not_attach_unrelated_same_year_search_result(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))

    def fake_get(path, params=None):
        return {
            "/search/shows": [
                {"show": {"id": 9940, "name": "Trapped", "premiered": "2008-11-30"}},
                {"show": {"id": 999, "name": "Unrelated", "premiered": "2015-01-01"}},
            ],
            "/shows/999/akas": [{"name": "Another Show"}],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    assert provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", show="Trapped", year=2015,
    )) == []


def test_tvmaze_uses_show_tvdb_id_instead_of_title_search(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))
    calls = []

    def fake_get(path, params=None):
        calls.append((path, params))
        return {
            "/lookup/shows": {"id": 10363, "name": "Ófærð", "premiered": "2015-12-27"},
            "/shows/10363/cast": [],
            "/shows/10363/episodebynumber": {"id": 537146},
            "/episodes/537146/guestcast": [],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", show="Trapped", year=2015,
        media_type="episode", unique_ids={"tmdb": "1151773"},
        show_unique_ids={"tvdb": "300754", "tmdb": "64852"},
    ))

    assert calls[0] == ("/lookup/shows", {"thetvdb": "300754"})
    assert not any(path == "/search/shows" for path, _params in calls)


def test_tvmaze_lookup_failure_falls_back_to_title_search(tmp_path, monkeypatch):
    provider = TvmazeMetadataProvider(settings(tmp_path))

    def fake_get(path, params=None):
        if path == "/lookup/shows":
            response = httpx.Response(404, request=httpx.Request("GET", "https://api.tvmaze.com/lookup/shows"))
            response.raise_for_status()
        return {
            "/search/shows": [{"show": {"id": 10363, "name": "Trapped", "premiered": "2015-12-27"}}],
            "/shows/10363/cast": [],
            "/shows/10363/episodebynumber": {"id": 537146},
            "/episodes/537146/guestcast": [],
        }[path]

    monkeypatch.setattr(provider, "_get", fake_get)
    assert provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", show="Trapped", year=2015,
        show_unique_ids={"tvdb": "missing"},
    )) == []


def test_tmdb_keeps_episode_and_show_ids_separate(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        return {"cast": []}

    monkeypatch.setattr(provider, "_get", fake_get)
    provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", media_type="episode",
        unique_ids={"tmdb": "1151773"}, show_unique_ids={"tmdb": "64852"},
    ))

    assert calls == ["/tv/64852/season/1/episode/1/credits"]


def test_tmdb_legacy_episode_id_is_not_used_as_show_id(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        if path == "/search/tv":
            return {"results": [{"id": 64852, "name": "Trapped", "first_air_date": "2015-12-27"}]}
        return {"cast": []}

    monkeypatch.setattr(provider, "_get", fake_get)
    provider.get_cast(MediaPayload(
        file="nfs://nas/media/Trapped - S01E01.mkv", media_type="episode",
        unique_ids={"tmdb": "1151773"}, show="Trapped", year=2015,
    ))

    assert calls == ["/search/tv", "/tv/64852/season/1/episode/1/credits"]


def test_tmdb_person_info_picks_known_for_without_self_talk_guest_or_current(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        assert path == "/person/5294" and params == {"append_to_response": "combined_credits"}
        return {
            "name": "Chiwetel Ejiofor", "biography": " A British actor. ", "birthday": "1977-07-10",
            "deathday": None, "profile_path": "/c.jpg", "known_for_department": "Acting",
            "combined_credits": {"cast": [
                {"id": 286217, "media_type": "movie", "title": "The Martian", "release_date": "2015-09-30",
                 "vote_count": 20000, "character": "Vincent Kapoor"},
                {"id": 76203, "media_type": "movie", "title": "12 Years a Slave", "release_date": "2013-10-18",
                 "vote_count": 11000, "poster_path": "/12.jpg", "character": "Solomon Northup"},
                {"id": 1, "media_type": "tv", "name": "Late Show", "first_air_date": "2015-09-08",
                 "vote_count": 50000, "genre_ids": [10767], "character": "Himself", "episode_count": 2},
                {"id": 2, "media_type": "tv", "name": "Guest Show", "first_air_date": "2001-01-01",
                 "vote_count": 30000, "character": "Doctor", "episode_count": 1},
                {"id": 3, "media_type": "movie", "title": "Awards Night", "release_date": "2014-03-02",
                 "vote_count": 9000, "character": "Self"},
                {"id": 4, "media_type": "tv", "name": "The Shadow Line", "first_air_date": "2011-05-05",
                 "vote_count": 200, "character": "Jonah Gabriel", "episode_count": 7},
                {"id": 76203, "media_type": "movie", "title": "12 Years a Slave", "vote_count": 11000},
                {"id": 284052, "media_type": "movie", "title": "Doctor Strange", "release_date": "2016-10-25",
                 "vote_count": 21000, "character": "Mordo"},
            ]},
        }

    monkeypatch.setattr(provider, "_get", fake_get)
    info = provider.person_info("tmdb:5294", exclude={"movie:286217"})
    assert info["name"] == "Chiwetel Ejiofor"
    assert info["biography"] == "A British actor."
    assert info["birthday"] == "1977-07-10" and info["deathday"] is None
    assert info["image"] == "https://image.tmdb.org/t/p/w342/c.jpg"
    assert [(k["title"], k["media_type"], k["year"]) for k in info["known_for"]] == [
        ("Doctor Strange", "movie", 2016), ("12 Years a Slave", "movie", 2013), ("The Shadow Line", "tv", 2011)]
    assert info["known_for"][1]["poster"] == "https://image.tmdb.org/t/p/w185/12.jpg"
    provider.person_info("tmdb:5294")
    assert calls == ["/person/5294"]  # cached


@pytest.mark.parametrize("person_id", [None, "kodi:578", "tvmaze:578"])
def test_tmdb_person_info_crew_uses_their_department_and_name_search(tmp_path, monkeypatch, person_id):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))

    def fake_get(path, params=None):
        if path == "/search/person":
            return {"results": [{"id": 578}]}
        return {"name": "Ridley Scott", "known_for_department": "Directing", "combined_credits": {
            "cast": [{"id": 9, "media_type": "movie", "title": "Cameo", "vote_count": 99999}],
            "crew": [
                {"id": 78, "media_type": "movie", "title": "Blade Runner", "release_date": "1982-06-25",
                 "vote_count": 14000, "department": "Directing", "job": "Director"},
                {"id": 7, "media_type": "movie", "title": "Produced Only", "vote_count": 50000,
                 "department": "Production", "job": "Producer"},
            ]}}

    monkeypatch.setattr(provider, "_get", fake_get)
    info = provider.person_info(person_id, name="Ridley Scott")
    assert info["id"] == "tmdb:578"
    assert [k["title"] for k in info["known_for"]] == ["Blade Runner"]
    assert info["biography"] == "" and info["birthday"] is None


def test_tmdb_person_info_without_token_is_none(tmp_path):
    assert TmdbMetadataProvider(settings(tmp_path)).person_info("tmdb:1") is None


@pytest.mark.parametrize("person_id", ["tmdb:", "tmdb:1/2", "tmdb:１２", "tmdb:a"])
def test_tmdb_person_requests_skip_invalid_ids(tmp_path, monkeypatch, person_id):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))

    def unexpected_request(path, params=None):
        pytest.fail("Invalid TMDb person ID triggered a provider request")

    monkeypatch.setattr(provider, "_get", unexpected_request)
    assert provider.person_info(person_id, name="Actor") is None
    assert provider.get_person_images(person_id) == []
    assert provider.person_aliases(person_id) == ()
    assert provider.get_person_images("tvmaze:1") == []
    assert provider.person_aliases("kodi:1") == ()


def test_tmdb_person_info_checks_id_from_search_result(tmp_path, monkeypatch):
    provider = TmdbMetadataProvider(settings(tmp_path, tmdb_token="token"))

    def fake_get(path, params=None):
        assert path == "/search/person"
        return {"results": [{"id": "invalid"}]}

    monkeypatch.setattr(provider, "_get", fake_get)
    assert provider.person_info(None, name="Actor") is None


def test_a_name_with_and_without_its_accents_is_one_person():
    """The Rings of Power on CB1, 2026-12-28: a right 62% was only Possible, his own twin was the runner-up."""
    from xray.metadata.providers import PersonMetadata, _merge_cast

    merged = _merge_cast([PersonMetadata("tmdb:1100144", "Ismael Cruz Cordova", ["Arondir"], ["https://a/1.jpg"])],
                         [PersonMetadata("tvmaze:20431", "Ismael Cruz C\u00f3rdova", ["Arondir"], ["https://b/2.jpg"])])
    assert [(p.external_id, p.image_urls, p.external_aliases) for p in merged] == [
        ("tmdb:1100144", ["https://a/1.jpg", "https://b/2.jpg"], ["tvmaze:20431"])]


def test_marks_that_make_another_letter_or_another_person_keep_people_apart():
    from xray.metadata.providers import PersonMetadata, _merge_cast
    from xray.metadata.tvdb import fold

    assert fold("Ismael Cruz C\u00f3rdova") == fold("ISMAEL Cruz Co\u0301rdova") == "ismaelcruzcordova"
    assert fold("\u30ab\u30c8\u30a6") != fold("\u30ac\u30c8\u30a6")  # Kato, Gato
    assert fold("\u0439") != fold("\u0438") and fold("\uae40") == fold("\u1100\u1175\u11b7") and fold("---") == ""
    merged = _merge_cast([PersonMetadata("tvmaze:1", "Zoe Smith"), PersonMetadata("tvmaze:2", "Zo\u00eb Smith")], [])
    assert [person.external_id for person in merged] == ["tvmaze:1", "tvmaze:2"]


def test_two_actors_of_one_name_stay_two_people():
    from xray.metadata.providers import PersonMetadata, _merge_cast

    first = PersonMetadata("tmdb:1", "John Smith", ["Cop"], ["https://a/1.jpg"])
    second = PersonMetadata("tmdb:2", "John Smith", ["Waiter"], ["https://a/2.jpg"])
    kodi = PersonMetadata("kodi:x", "John Smith", ["Cop"])
    merged = _merge_cast(_merge_cast([first, second], [second]), [kodi])
    assert [(p.external_id, p.roles, p.image_urls, p.external_aliases) for p in merged] == [
        ("tmdb:1", ["Cop"], ["https://a/1.jpg"], ["kodi:x"]), ("tmdb:2", ["Waiter"], ["https://a/2.jpg"], [])]
