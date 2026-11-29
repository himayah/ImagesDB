"""インストール済みの外部ツール(Pythonパッケージ)の名前・版数・ライセンス種別を
一覧する(`imgdb licenses`の実体)。名前・版数・ライセンスをソースコード中に
決め打ちで記録するのではなく、実行時に実際にインストールされているパッケージの
メタデータ(`importlib.metadata`)から都度動的に取り出す。これにより依存関係が
更新されても記載が古くなったり漏れたりすることがない。"""
from __future__ import annotations

import importlib.metadata as metadata
from dataclasses import asdict, dataclass

from imgdb.i18n import t

# imgdb自身はここでいう「外部ツール」ではないため除外する
# (ライセンス情報を決め打ちしないという方針とは無関係で、単なる自己除外)。
_SELF_PACKAGE_NAMES = {"imgdb"}

# License-Expression・Classifierのいずれも無い場合に、Licenseフィールドの全文
# (著作権表示・条文全体が入っていることがあり、数万文字に及ぶパッケージもある)
# をそのまま出すのは実用的でないため、短い1行として扱ってよい長さの上限。
_SHORT_LICENSE_MAX_LEN = 80


@dataclass
class ThirdPartyPackage:
    name: str
    version: str
    license: str
    license_source: str  # "license-expression" | "classifier" | "license-field" | "license-field-first-line" | "unknown"
    home_page: str | None


def _extract_home_page(dist) -> str | None:
    md = dist.metadata
    home_page = md.get("Home-page")
    if home_page:
        return home_page
    for url in md.get_all("Project-URL") or []:
        # "Homepage, https://..." や "Repository, https://..." の形式
        return url.split(",", 1)[-1].strip()
    return None


def _extract_license(dist) -> tuple[str, str]:
    """(ライセンス表記, 取得方法)を返す。優先順位:
    1. License-Expression(PEP 639のSPDX式、最も信頼できる)
    2. Classifier: License :: ...(配布時の分類情報)
    3. Licenseフィールドが短い(1行)場合はそのまま
    4. Licenseフィールドが長い(全文埋め込み)場合は1行目だけを「推定」として使う
    5. いずれも無ければ「不明」とする(実際にライセンスが無い訳ではなく、
       メタデータに機械可読な記載が無いだけなので、その旨を明示する)"""
    md = dist.metadata
    expr = md.get("License-Expression")
    if expr:
        return expr, "license-expression"

    classifiers = [
        c.split(" :: ")[-1] for c in md.get_all("Classifier", []) if c.startswith("License ::")
    ]
    if classifiers:
        return "; ".join(sorted(set(classifiers))), "classifier"

    license_field = md.get("License")
    if license_field and license_field.strip() and license_field.strip().upper() != "UNKNOWN":
        text = license_field.strip()
        if len(text) <= _SHORT_LICENSE_MAX_LEN and "\n" not in text:
            return text, "license-field"
        first_line = text.splitlines()[0].strip()
        if first_line and len(first_line) <= _SHORT_LICENSE_MAX_LEN:
            return first_line, "license-field-first-line"

    return t("license_unknown"), "unknown"


def list_third_party_packages() -> list[ThirdPartyPackage]:
    """現在のPython環境(imgdbを実行している仮想環境)にインストール済みの
    全パッケージを対象にする。直接の依存関係(pyproject.tomlのdependencies)に
    限定しないのは、そこに書かれていない間接的な依存先(torch・numpy等)も
    実際にはimgdbの実行時に読み込まれ、そのライセンスを同じく順守すべきため。"""
    seen: set[str] = set()
    result: list[ThirdPartyPackage] = []
    for dist in metadata.distributions():
        name = dist.metadata.get("Name") or dist.metadata.get("Summary") or "?"
        if name in _SELF_PACKAGE_NAMES or name.lower() in seen:
            continue
        seen.add(name.lower())
        license_text, source = _extract_license(dist)
        result.append(ThirdPartyPackage(
            name=name,
            version=dist.version,
            license=license_text,
            license_source=source,
            home_page=_extract_home_page(dist),
        ))
    result.sort(key=lambda p: p.name.lower())
    return result


def list_third_party_packages_as_dicts() -> list[dict]:
    return [asdict(p) for p in list_third_party_packages()]
