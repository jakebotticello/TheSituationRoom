"""P52-3: the seam a pull request is resolved through. No path here runs a chair's ssh, reads a credential or fetches
anything: P52-28's LocalPulls reads the pull refs somebody has already fetched into the repository.

    provider.name                              # "local-pulls", ...
    provider.fetch(repo, root, number)         # -> {base, head, title?, url?, note?}, with both commits in `root`

    Remote(provider).pull_request(repo, root, number) -> (a `pr` Target, notes)

With no provider, or when it cannot answer, the refusal is `unavailable` and says which."""
from . import codeboard_model as model, codeboard_source

TOLD = ("title", "url")
SNAPSHOT = "local cached test-merge snapshot; current base freshness unknown"


class LocalPulls:
    """A GitHub pull request as its refs/pull/N/head and refs/pull/N/merge stand in the repository. The merge ref is
    the forge's test merge; that its parents are (base, head) is [UNVERIFIED] until a walk over a real pull request.
    Nothing records when either ref was fetched."""
    name = "local-pulls"

    def fetch(self, repo, root, number):
        refs = [f"refs/pull/{number}/head", f"refs/pull/{number}/merge"]
        head, merge = found = [codeboard_source.commit_id(root, ref) for ref in refs]
        missing = [ref for ref, commit in zip(refs, found) if commit is None]
        if missing:
            specs = " ".join(f"+{ref}:{ref}" for ref in refs)
            codeboard_source.refuse("unavailable", f"{self.name}: {' and '.join(missing)} not in '{repo}', and the room "
                                                   f"fetches nothing; run git fetch <remote> {specs} yourself, or use "
                                                   "a commits board")
        # `merge` is an id from here on: a ref that moves meanwhile changes nothing in this answer
        parents = codeboard_source.git(root, "rev-list", "--parents", "-n", "1", merge).decode("ascii").split()[1:]
        if len(parents) != 2 or parents[1] != head:
            codeboard_source.refuse("unavailable", f"{self.name}: {refs[1]} ({merge}) does not have {refs[0]} ({head}) "
                                                   "as its second parent; fetch both again, or use a commits board")
        said = f"{SNAPSHOT} (head {head}, merge {merge}, base parent {parents[0]}; fetch time unknown)"
        return {"base": parents[0], "head": head, "title": said, "note": said}


class Remote:
    def __init__(self, provider=None):
        self.provider = provider

    def pull_request(self, repo, root, number):
        """-> (target, notes): the pull request's base and head commits as the provider tells them. `base` is where the
        head left the base branch, which is what a review of the request compares against."""
        if self.provider is None:
            codeboard_source.refuse("unavailable", "no remote provider is configured for pull requests")
        try:
            told = self.provider.fetch(repo, root, number)
            tip, head = told["base"], told["head"]
        except model.CodeboardError:
            raise
        except Exception as e:                              # noqa: BLE001: a transport's failure is an unavailable PR
            codeboard_source.refuse("unavailable", f"{self.provider.name}: pull request {number} could not be read "
                                                   f"({type(e).__name__}: {e})")
        for commit in (tip, head):
            if codeboard_source.commit_id(root, commit) != commit:
                codeboard_source.refuse("unavailable", f"{self.provider.name}: pull request {number} names commit "
                                                       f"{commit}, which is not in '{repo}'")
        base = codeboard_source.git(root, "merge-base", tip, head, ok=(0, 1)).decode("ascii", "replace").strip()
        if not base:
            codeboard_source.refuse("unavailable", f"pull request {number}: base and head share no history")
        return ({"kind": "pr", "provider": self.provider.name, "number": number, "base": base, "head": head,
                 **{key: told[key] for key in TOLD if key in told}},
                [told["note"]] if "note" in told else [])
