// A panel button for the Dell's input: a click runs monitor-input.sh, which
// hands the monitor to the machine on its other cable. Seen from this
// desktop that is the ThinkPad, hence the laptop. The widget's keyboard
// shortcut, if one is set in its settings, does the same.
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as P5Support

PlasmoidItem {
    id: root

    preferredRepresentation: fullRepresentation
    Plasmoid.icon: "computer-laptop-symbolic"
    Plasmoid.onActivated: switchInput()

    function switchInput() {
        shell.connectSource("$HOME/Code/Dotfiles/scripts/monitor-input.sh")
    }

    // the engine runs a command when its source is connected: disconnected
    // as it ends, the next click runs it again
    P5Support.DataSource {
        id: shell
        engine: "executable"
        onNewData: source => disconnectSource(source)
    }

    // a square as thick as the panel, like the launchers' icons
    fullRepresentation: MouseArea {
        Layout.minimumWidth: Plasmoid.formFactor === PlasmaCore.Types.Horizontal ? height : Kirigami.Units.iconSizes.small
        Layout.minimumHeight: Plasmoid.formFactor === PlasmaCore.Types.Vertical ? width : Kirigami.Units.iconSizes.small
        hoverEnabled: true
        onClicked: root.switchInput()

        Kirigami.Icon {
            anchors.fill: parent
            source: Plasmoid.icon
            active: parent.containsMouse
        }
    }
}
