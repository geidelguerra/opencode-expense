import QtQuick
import QtQuick.Effects
import qs.Commons

// The official OpenCode mark, painted as a monochrome silhouette in the
// surface's foreground colour so it reads on any theme.
Item {
  id: root

  property color color: Commons.Color.foreground
  property real size: Style.bar.iconCanvas

  implicitWidth: size
  implicitHeight: size
  width: size
  height: size

  Image {
    id: mark
    anchors.fill: parent
    source: Qt.resolvedUrl("assets/opencode.svg")
    fillMode: Image.PreserveAspectFit
    sourceSize.width: Math.round(Math.min(width, height) * Screen.devicePixelRatio)
    sourceSize.height: Math.round(Math.min(width, height) * Screen.devicePixelRatio)
    visible: false
    layer.enabled: true
  }

  Rectangle {
    anchors.fill: mark
    color: root.color
    layer.enabled: true
    layer.effect: MultiEffect {
      maskEnabled: true
      maskSource: mark
      maskThresholdMin: 0.5
      maskSpreadAtMin: 1.0
    }
  }
}
