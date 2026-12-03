"""Validated input/output contracts.

Tool *input* models are the security boundary between the model and GitHub:
the model can only choose values for these fields, and Python builds the
search query from them. `extra="forbid"` rejects any field the model invents.

Tool *output* models define exactly which retrieved fields reach the model
(no issue bodies, comments, emails or other unnecessary personal data).

`AgentResult` is the final structured answer shown in the UI and scored by
the evaluator. Its typed fields (facts, listed_items, author_rankings,
comparisons) mean evaluation never has to parse numbers out of prose.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

REPO_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
LABEL_PATTERN = re.compile(r"^[^\"\n\r\t\\]{1,50}$")


def validate_repository(value: str) -> str:
    value = value.strip()
    if value.startswith("https://github.com/"):
        value = value.removeprefix("https://github.com/").strip("/")
    if not REPO_PATTERN.match(value) or value.split("/")[1] in {".", ".."}:
        raise ValueError("repository must be in 'owner/repository' format, e.g. 'encode/httpx'")
    return value


RepoName = Annotated[str, AfterValidator(validate_repository)]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------- tool inputs

class GetRepositoryInput(StrictInput):
    repository: RepoName = Field(description="Repository in owner/repository format, e.g. 'encode/httpx'.")



class SearchMergedPRsInput(StrictInput):
    repository: RepoName = Field(description="Repository in owner/repository format.")
    start_date: date = Field(description="First merge date to include (YYYY-MM-DD, UTC, inclusive).")
    end_date: date = Field(description="Last merge date to include (YYYY-MM-DD, UTC, inclusive).")
    mode: Literal["count", "list"] = Field(
        description="'count' returns GitHub's total only; 'list' also returns PR records.")
    limit: int = Field(default=10, ge=1, le=50,
                       description="Maximum PR records returned in list mode (1-50).")
    all_requested: bool = Field(
        default=False,
        description="List mode: true when the user asked for ALL/every matching record (not a specific number). "
                    "If more records exist than can be returned, the list is then reported as incomplete.")
    order: Literal["merged_asc", "merged_desc"] = Field(
        default="merged_asc",
        description="List mode ordering by actual merge time: 'merged_asc' = earliest merged first, "
                    "'merged_desc' = most recently merged first. Ignored in count mode.")


    @model_validator(mode="after")
    def _check_dates(self) -> "SearchMergedPRsInput":
        if self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")
        return self


class SearchIssuesInput(StrictInput):
    repository: RepoName = Field(description="Repository in owner/repository format.")
    state: Literal["open", "closed"] = Field(description="Issue state.")
    label: str | None = Field(default=None, description="Optional exact label name, e.g. 'bug'.")
    created_start: date | None = Field(default=None, description="Optional earliest creation date (YYYY-MM-DD, inclusive).")
    created_end: date | None = Field(default=None, description="Optional latest creation date (YYYY-MM-DD, inclusive).")
    sort: Literal["created", "updated", "comments"] = Field(default="created", description="Sort field.")
    direction: Literal["asc", "desc"] = Field(default="desc", description="Sort direction.")
    mode: Literal["count", "list"] = Field(description="'count' returns the total only; 'list' also returns issues.")
    limit: int = Field(default=10, ge=1, le=50, description="Maximum issues returned in list mode (1-50).")
    all_requested: bool = Field(
        default=False,
        description="List mode: true when the user asked for ALL/every matching record (not a specific number). "
                    "If more records exist than can be returned, the list is then reported as incomplete.")


    @field_validator("label")
    @classmethod
    def _check_label(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not LABEL_PATTERN.match(value):
            raise ValueError("label must be 1-50 characters without quotes, backslashes or newlines")
        return value

    @model_validator(mode="after")
    def _check_dates(self) -> "SearchIssuesInput":
        if self.created_start and self.created_end and self.created_start > self.created_end:
            raise ValueError("created_start must not be after created_end")
        return self


class PRAuthorStatsInput(StrictInput):
    repository: RepoName = Field(description="Repository in owner/repository format.")
    start_date: date = Field(description="First merge date to include (YYYY-MM-DD, UTC, inclusive).")
    end_date: date = Field(description="Last merge date to include (YYYY-MM-DD, UTC, inclusive).")
    top_k: int = Field(default=5, ge=1, le=20, description="Number of authors to return (1-20).")


    @model_validator(mode="after")
    def _check_dates(self) -> "PRAuthorStatsInput":
        if self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")
        return self


# --------------------------------------------------------------- tool outputs

class RepositoryInfo(BaseModel):
    repository: str
    description: str | None
    url: str
    primary_language: str | None
    stars: int
    forks: int
    archived: bool
    retrieved_at: str
    note: str = ("GitHub's open_issues_count includes pull requests, so it is not "
                 "reported here; use search_issues for issue-only counts.")


class PRRecord(BaseModel):
    number: int
    title: str
    author: str | None
    merged_at: str | None
    url: str


class IssueRecord(BaseModel):
    number: int
    title: str
    state: str
    created_at: str
    updated_at: str
    labels: list[str]
    url: str


class SearchMeta(BaseModel):
    """Provenance and completeness fields shared by all search tools."""

    repository: str
    search_query: str
    api_total_count: int = Field(description="GitHub search-index total for the query.")
    total_count_reliable: bool = Field(
        description="False if GitHub flagged the search as incomplete (timed out).")
    retrieved_count: int = Field(description="Distinct records actually downloaded.")
    pages_fetched: int
    complete: bool | None = Field(
        description="List mode: True if the list is exactly what was requested: the first `limit` "
                    "records in the stated order (or all of them, if fewer exist). "
                    "Count mode: null (not applicable; records are not enumerated).")
    more_records_exist: bool = Field(
        description="List mode: True if more records match than were returned (for example because of "
                    "the requested limit). Not a retrieval failure by itself. Always False in count mode.")
    search_url: str = Field(description="Public GitHub web search URL for verification.")
    warnings: list[str] = []


class SearchMergedPRsResult(SearchMeta):
    start_date: str
    end_date: str
    mode: str
    ordering: str | None = None
    retrieval_method: str | None = Field(
        default=None, description="List mode: how the population was retrieved (single search or adaptive date splitting).")
    records: list[PRRecord] = []


class SearchIssuesResult(SearchMeta):
    state: str
    label: str | None
    created_start: str | None
    created_end: str | None
    mode: str
    ordering: str | None = None
    records: list[IssueRecord] = []


class AuthorCount(BaseModel):
    rank: int
    author: str
    merged_pr_count: int
    is_bot: bool
    evidence_pr_urls: list[str]


class PRAuthorStatsResult(BaseModel):
    repository: str
    start_date: str
    end_date: str
    search_query: str
    search_url: str
    api_total_count: int
    total_prs_considered: int
    pages_fetched: int
    complete: bool
    ranking_is_partial: bool
    retrieval_method: str = Field(description="Single search, or adaptive date splitting with the number of partitions.")
    tie_breaker: str = "merged PR count descending, then author login ascending (case-insensitive)"
    authors: list[AuthorCount]
    warnings: list[str] = []


# ----------------------------------------------------------------- agent I/O

class Plan(BaseModel):
    steps: list[str] = Field(min_length=1, max_length=8,
                             description="Short, user-readable planned actions.")


Status = Literal["success", "partial", "needs_clarification", "unsupported", "error"]
Metric = Literal[
    "merged_pr_count", "issue_count", "stars", "forks", "primary_language",
    "description", "archived", "other",
]


class Fact(BaseModel):
    repository: str
    metric: Metric
    value: int | float | str | bool | None
    start_date: str | None = None
    end_date: str | None = None
    state: str | None = None
    label: str | None = None
    source_tool: str | None = None


class ListedItem(BaseModel):
    repository: str
    kind: Literal["pull_request", "issue"]
    number: int
    title: str
    url: str


class AuthorRanking(BaseModel):
    repository: str
    start_date: str
    end_date: str
    rank: int
    author: str
    merged_pr_count: int
    partial: bool


class Reference(BaseModel):
    title: str
    url: str


class ModelFinalAnswer(BaseModel):
    """What the model must return in the finalisation step (no run_id/comparisons)."""

    status: Status
    answer: str
    facts: list[Fact] = []
    listed_items: list[ListedItem] = []
    author_rankings: list[AuthorRanking] = []
    references: list[Reference] = []
    limitations: list[str] = []
    resolved_date_ranges: list[str] = Field(
        default=[], description="Every date range used, as 'YYYY-MM-DD..YYYY-MM-DD' with what it applied to.")


class Comparison(BaseModel):
    """Computed by Python from facts, never by the model."""

    metric: str
    qualifiers: dict[str, str | None]
    values: dict[str, int | float]
    leader: str | None
    difference: int | float


class AgentResult(ModelFinalAnswer):
    run_id: str
    comparisons: list[Comparison] = []
    metrics: dict = {}
