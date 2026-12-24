from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Track:
    id: str
    title: str
    artists: str
    album: str = ""
    cover_url: str = ""
    duration_ms: int = 0
    url: str = ""
    explicit: bool = False

    @property
    def duration_s(self) -> float:
        return round(self.duration_ms / 1000, 1)

    @property
    def duration_label(self) -> str:
        total = max(0, int(round(self.duration_ms / 1000)))
        minutes, seconds = divmod(total, 60)
        return f"{minutes}:{seconds:02d}"

    @property
    def spotify_url(self) -> str:
        return self.url or f"https://open.spotify.com/track/{self.id}"

    def to_row(self) -> tuple:
        return (
            self.id,
            self.title,
            self.artists,
            self.album,
            self.cover_url,
            int(self.duration_ms),
            self.spotify_url,
            1 if self.explicit else 0,
        )

    @classmethod
    def from_row(cls, row) -> "Track":
        return cls(
            id=row[0],
            title=row[1],
            artists=row[2],
            album=row[3] or "",
            cover_url=row[4] or "",
            duration_ms=int(row[5] or 0),
            url=row[6] or f"https://open.spotify.com/track/{row[0]}",
            explicit=bool(row[7]),
        )


@dataclass(slots=True)
class SearchHit:
    track: Track
    accuracy: int


@dataclass(slots=True)
class SearchResult:
    query: str
    hits: list[SearchHit]
    cached: bool = False
