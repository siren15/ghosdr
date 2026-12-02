import importlib.util
from pathlib import Path

import pytest

_QT_BUNDLE = (
    Path(__file__).resolve().parents[1] / "packaging" / "qt_bundle.py"
)
_SPEC = importlib.util.spec_from_file_location("ghosdr_qt_bundle", _QT_BUNDLE)
assert _SPEC is not None and _SPEC.loader is not None
qt_bundle = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(qt_bundle)

is_unneeded_qt_path = qt_bundle.is_unneeded_qt_path


@pytest.mark.parametrize(
    "dest",
    [
        (
            "PySide6/Qt/qml/QtQuick/Controls/FluentWinUI3/light/images/"
            "pageindicatordelegate-indicator-delegate-current-pressed@3x.png"
        ),
        (
            "PySide6/Qt/qml/Qt/labs/assetdownloader/objects-RelWithDebInfo/"
            "QmlAssetDownloaderPrivate_resources_1/.qt/rcc/"
            "qrc_qmake_Qt_labs_assetdownloader_init.cpp.o"
        ),
        "PySide6/Qt/qml/QtQuick/Controls/objects-Debug/plugin/plugin.cpp.o",
        "PySide6/Qt/translations/qt_en.qm",
        "PySide6/translations/qt_en.qm",
        "_internal/PySide6/Qt/qml/QtQuick/Controls/objects-Debug/plugin.cpp.o",
        "PySide6/QtCore.pyi",
        "PySide6/doc/index.html",
        "PySide6/include/QtCore/qglobal.h",
        "PySide6/Qt/typesystems/typesystem_webenginecore.xml",
    ],
)
def test_unneeded_qt_paths_are_rejected(dest: str) -> None:
    assert is_unneeded_qt_path(dest) is True


@pytest.mark.parametrize(
    "dest",
    [
        "PySide6/Qt/plugins/platforms/qwindows.dll",
        "PySide6/Qt/plugins/imageformats/qjpeg.dll",
        "PySide6/Qt/resources/icudtl.dat",
        "PySide6/Qt/resources/qtwebengine_resources.pak",
        "PySide6/Qt/translations/qtwebengine_locales/en-US.pak",
        "PySide6/Qt/lib/cmake/Qt6/Qt6Config.cmake",
        "PySide6/Qt6Core.dll",
        "PySide6/QtWebEngineWidgets.pyd",
        "PySide6/support/deprecated.py",
        "otherpkg/qml/build/artifact.cpp.o",
        "otherpkg/doc/index.html",
    ],
)
def test_runtime_qt_paths_are_kept(dest: str) -> None:
    assert is_unneeded_qt_path(dest) is False


def test_windows_path_separators_are_handled() -> None:
    artifact = (
        "PySide6\\Qt\\qml\\Qt\\labs\\assetdownloader\\objects-RelWithDebInfo\\"
        "QmlAssetDownloaderPrivate_resources_1\\.qt\\rcc\\plugin.cpp.o"
    )

    assert is_unneeded_qt_path(artifact) is True
    assert is_unneeded_qt_path("PySide6\\Qt\\plugins\\platforms\\qwindows.dll") is False


def test_prune_entries_keeps_runtime_files_and_drops_artifacts() -> None:
    entries = [
        ("PySide6/Qt/plugins/platforms/qwindows.dll", "/src/platform.dll", "BINARY"),
        (
            "PySide6/Qt/qml/QtQuick/Controls/objects-Debug/plugin/plugin.cpp.o",
            "/src/plugin.cpp.o",
            "DATA",
        ),
        ("PySide6/Qt/resources/icudtl.dat", "/src/icudtl.dat", "DATA"),
    ]

    assert qt_bundle.prune_entries(entries) == [entries[0], entries[2]]
