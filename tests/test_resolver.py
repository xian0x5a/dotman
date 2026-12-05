from __future__ import annotations

import pytest

from dotman.resolver import (
    ResolverOption,
    build_package_field_kinds,
    build_package_match_fields,
    build_target_field_kinds,
    build_target_match_fields,
    build_full_spec_selector_field_kinds,
    build_full_spec_selector_match_fields,
    build_profile_field_kinds,
    build_profile_match_fields,
    build_selector_field_kinds,
    build_selector_match_fields,
    rank_resolver_option,
)


def test_rank_resolver_option_prefers_segment_prefix_over_mid_segment_substring() -> None:
    sunshine = ResolverOption(
        display_label="sandbox/sunshine",
        match_fields=build_selector_match_fields(repo_name="sandbox", selector="sunshine"),
        field_kinds=build_selector_field_kinds(),
    )
    linux_meta = ResolverOption(
        display_label="sandbox/host/linux-meta",
        match_fields=build_selector_match_fields(repo_name="sandbox", selector="host/linux-meta"),
        field_kinds=build_selector_field_kinds(),
    )

    assert rank_resolver_option(query="s", option=sunshine) < rank_resolver_option(query="s", option=linux_meta)


def test_rank_resolver_option_treats_profile_matches_as_weaker_fallback() -> None:
    selector_hit = ResolverOption(
        display_label="sandbox/host/linux-meta@default",
        match_fields=build_full_spec_selector_match_fields(
            repo_name="sandbox",
            selector="host/linux-meta",
            profile="default",
        ),
        field_kinds=build_full_spec_selector_field_kinds(),
    )
    profile_only_hit = ResolverOption(
        display_label="sandbox/sunshine@host/linux",
        match_fields=build_full_spec_selector_match_fields(
            repo_name="sandbox",
            selector="sunshine",
            profile="host/linux",
        ),
        field_kinds=build_full_spec_selector_field_kinds(),
    )

    assert rank_resolver_option(query="linux", option=selector_hit) < rank_resolver_option(
        query="linux",
        option=profile_only_hit,
    )


def test_profile_ranking_uses_simple_match_instead_of_segment_scoring() -> None:
    profile_prefix = ResolverOption(
        display_label="linux/work",
        match_fields=build_profile_match_fields(profile="linux/work"),
        field_kinds=build_profile_field_kinds(),
    )
    profile_substring = ResolverOption(
        display_label="host/linux",
        match_fields=build_profile_match_fields(profile="host/linux"),
        field_kinds=build_profile_field_kinds(),
    )

    assert rank_resolver_option(query="linux", option=profile_prefix) < rank_resolver_option(
        query="linux",
        option=profile_substring,
    )


REPO = "main"


def _package(package_id: str) -> tuple[str, ResolverOption]:
    return (
        f"package {package_id}",
        ResolverOption(
            display_label=f"{REPO}:{package_id}",
            match_fields=build_package_match_fields(repo_name=REPO, package_id=package_id),
            field_kinds=build_package_field_kinds(),
        ),
    )


def _target(package_id: str, target_name: str) -> tuple[str, ResolverOption]:
    return (
        f"target {target_name}",
        ResolverOption(
            display_label=f"{REPO}:{package_id}.{target_name}",
            match_fields=build_target_match_fields(repo_name=REPO, package_id=package_id, target_name=target_name),
            field_kinds=build_target_field_kinds(),
        ),
    )


SSH_TARGET = ("linux/1password", "d_config_1password_ssh")
DESKTOP_TARGET = ("linux/1password", "f_local_share_applications_1password_quickaccess_desktop")


@pytest.mark.parametrize(
    ("query", "candidates", "expected_order"),
    [
        pytest.param(
            "1password",
            [_target(*SSH_TARGET), _target(*DESKTOP_TARGET), _package("linux/1password")],
            ["package linux/1password"],
            id="package-before-auto-named-targets",
        ),
        pytest.param(
            "password",
            [_target(*SSH_TARGET), _target(*DESKTOP_TARGET), _package("linux/1password")],
            ["package linux/1password"],
            id="package-leaf-substring-before-targets",
        ),
        pytest.param(
            "linux",
            [_package("linux/1password"), _package("linux/foo"), _package("host/linux")],
            ["package host/linux"],
            id="package-named-query-before-namespace-members",
        ),
        pytest.param(
            "ssh",
            [
                _target(*SSH_TARGET),
                _package("net/openssh"),
                _target("linux/1password", "ssh_config"),
            ],
            ["target ssh_config", "package net/openssh", "target d_config_1password_ssh"],
            id="match-quality-beats-kind-and-kind-breaks-ties",
        ),
        pytest.param(
            "password",
            [_target("1password/cli", "d_config_1password_ssh"), _package("1password/cli")],
            ["package 1password/cli"],
            id="namespace-only-match-still-before-own-target",
        ),
        pytest.param(
            "linux/1pass",
            [_package("alinux/1password"), _package("linux/1password")],
            ["package linux/1password"],
            id="slash-query-prefers-segment-boundary",
        ),
        pytest.param(
            "/ssh",
            [_package("a/b/sshx"), _package("net/ssh")],
            ["package net/ssh"],
            id="leading-separator-marks-boundary-not-content",
        ),
    ],
)
def test_rank_resolver_option_orders_candidates_by_match_quality_then_kind_then_name_segment(
    query: str,
    candidates: list[tuple[str, ResolverOption]],
    expected_order: list[str],
) -> None:
    ranked = sorted(candidates, key=lambda candidate: rank_resolver_option(query=query, option=candidate[1]))

    assert [name for name, _option in ranked][: len(expected_order)] == expected_order
