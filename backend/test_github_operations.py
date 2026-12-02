from unittest.mock import Mock, call

import pytest

from steward.github import GitHub, GitHubError


def test_create_label_then_add_labels():
    github = GitHub("owner/repo")
    github._request = Mock()

    assert github.execute({"op": "create_label", "name": "new label"}) == ""
    github.execute({"op": "add_labels", "number": 42, "labels": ["new label"]})
    assert github._request.call_args_list == [
        call("POST", "/repos/owner/repo/labels", write=True, json={"name": "new label", "color": "ededed"}),
        call("POST", "/repos/owner/repo/issues/42/labels", write=True, json={"labels": ["new label"]}),
    ]


def test_create_label_existing_and_other_errors():
    github = GitHub("owner/repo")
    github._request = Mock(side_effect=GitHubError("422 already_exists"))
    assert github.execute({"op": "create_label", "name": "existing"}) == ""
    github._request.side_effect = GitHubError("GitHub refused")
    with pytest.raises(GitHubError, match="refused"):
        github.execute({"op": "create_label", "name": "existing"})
    with pytest.raises(GitHubError, match="Unknown operation"):
        github.execute({"op": "unknown"})


def test_remove_label_encodes_single_path_segment():
    github = GitHub("owner/repo")
    github._request = Mock()
    github.execute({"op": "remove_labels", "number": 3, "labels": ["a/b #?% café"]})
    github._request.assert_called_once_with(
        "DELETE", "/repos/owner/repo/issues/3/labels/a%2Fb%20%23%3F%25%20caf%C3%A9", write=True
    )
