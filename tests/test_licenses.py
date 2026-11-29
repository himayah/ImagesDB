"""ops/licenses.pyの回帰テスト(imgdb licensesコマンドの実体)。名前・版数・
ライセンスは静的な一覧を持たず、実際にインストールされているパッケージの
メタデータから都度取り出す設計のため、実在のPython環境を対象に検証する。"""
from __future__ import annotations

from imgdb.i18n import set_lang
from imgdb.ops.licenses import (
    _extract_license,
    list_third_party_packages,
    list_third_party_packages_as_dicts,
)


def test_list_third_party_packages_excludes_self_and_is_sorted():
    packages = list_third_party_packages()
    names = [p.name for p in packages]
    assert "imgdb" not in names
    assert names == sorted(names, key=str.lower)
    assert len(packages) > 0


def test_list_third_party_packages_includes_a_known_dependency_with_clean_license():
    """fastapiはLicense-ExpressionまたはClassifierでMITを持つはずで、
    長い埋め込みテキストに頼る(unknown/推定)分岐には落ちないことを確認する。"""
    packages = {p.name.lower(): p for p in list_third_party_packages()}
    assert "fastapi" in packages
    fastapi = packages["fastapi"]
    assert "MIT" in fastapi.license
    assert fastapi.license_source in ("license-expression", "classifier")


def test_list_third_party_packages_as_dicts_matches_dataclass_fields():
    dicts = list_third_party_packages_as_dicts()
    assert dicts
    assert set(dicts[0].keys()) == {"name", "version", "license", "license_source", "home_page"}


class _FakeMetadata:
    def __init__(self, fields: dict, classifiers: list[str] | None = None):
        self._fields = fields
        self._classifiers = classifiers or []

    def get(self, key, default=None):
        return self._fields.get(key, default)

    def get_all(self, key, default=None):
        if key == "Classifier":
            return self._classifiers
        return default or []


class _FakeDist:
    def __init__(self, metadata):
        self.metadata = metadata


def test_extract_license_prefers_license_expression_over_classifier():
    dist = _FakeDist(_FakeMetadata(
        {"License-Expression": "Apache-2.0"},
        classifiers=["License :: OSI Approved :: MIT License"],
    ))
    license_text, source = _extract_license(dist)
    assert license_text == "Apache-2.0"
    assert source == "license-expression"


def test_extract_license_falls_back_to_classifier():
    dist = _FakeDist(_FakeMetadata({}, classifiers=["License :: OSI Approved :: BSD License"]))
    license_text, source = _extract_license(dist)
    assert license_text == "BSD License"
    assert source == "classifier"


def test_extract_license_uses_short_license_field_as_is():
    dist = _FakeDist(_FakeMetadata({"License": "MIT"}))
    license_text, source = _extract_license(dist)
    assert license_text == "MIT"
    assert source == "license-field"


def test_extract_license_uses_first_line_of_long_embedded_license_text():
    """scipy/pywebview等、Licenseフィールドに全文(数万文字)が入っている
    パッケージでも、1行目が短ければそれを推定ラベルとして使うことの確認。"""
    long_text = "BSD 3-Clause License\n\nCopyright (c) 2014, Someone\n" + ("All rights reserved. " * 500)
    dist = _FakeDist(_FakeMetadata({"License": long_text}))
    license_text, source = _extract_license(dist)
    assert license_text == "BSD 3-Clause License"
    assert source == "license-field-first-line"


def test_extract_license_unknown_when_nothing_usable():
    dist = _FakeDist(_FakeMetadata({"License": "UNKNOWN"}))
    license_text, source = _extract_license(dist)
    assert source == "unknown"
    assert "Unknown" in license_text


def test_extract_license_unknown_when_nothing_usable_japanese():
    set_lang("ja")
    try:
        dist = _FakeDist(_FakeMetadata({"License": "UNKNOWN"}))
        license_text, source = _extract_license(dist)
        assert source == "unknown"
        assert "不明" in license_text
    finally:
        set_lang("en")
