import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// The launcher window: one screen per flow state, the fixed copy from the
// design doc, and navigation shared by pad, keyboard and mouse (the pad is
// posted as arrow / Return / Esc key events, and every list is a ListView
// so arrows and Enter work the same everywhere).

Window {
    id: root
    visible: launcher.windowVisible
    width: 1280
    height: 720
    minimumWidth: 960
    minimumHeight: 540
    title: "Couchdogs"
    color: "#0e1116"

    function afterAction(index) {
        switch (index) {
        case 0: launcher.reconnect(); break
        case 1: launcher.changeServer(); break
        case 2: launcher.openMoonlight(); break
        case 3: launcher.quitApp(); break
        }
    }

    Loader {
        id: screen
        anchors.fill: parent
        sourceComponent: {
            switch (launcher.state) {
            case "no_moonlight": return noMoonlightScreen
            case "picking": return pickingScreen
            case "pairing": return pairingScreen
            case "countdown": return countdownScreen
            case "after_stream": return afterStreamScreen
            case "error": return errorScreen
            default: return blank
            }
        }
    }

    Component { id: blank; Item {} }

    // --- Install Moonlight first ------------------------------------------

    Component {
        id: noMoonlightScreen
        ColumnLayout {
            anchors.centerIn: parent
            spacing: 28
            Text {
                text: "Install Moonlight first"
                color: "white"
                font.pixelSize: 48
                font.bold: true
                Layout.alignment: Qt.AlignHCenter
            }
            Text {
                text: "Couchdogs streams through Moonlight. Install it from moonlight-stream.org, then choose it here."
                color: "#9aa4b2"
                font.pixelSize: 24
                horizontalAlignment: Text.AlignHCenter
                Layout.alignment: Qt.AlignHCenter
            }
            Button {
                text: "Choose Moonlight..."
                font.pixelSize: 28
                Layout.alignment: Qt.AlignHCenter
                onClicked: moonlightDialog.open()
                Component.onCompleted: forceActiveFocus()
            }
        }
    }

    FileDialog {
        id: moonlightDialog
        title: "Choose Moonlight"
        onAccepted: launcher.moonlightPicked(selectedFile)
    }

    // --- Pick a server ------------------------------------------------------

    Component {
        id: pickingScreen
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 48
            spacing: 24

            Text {
                text: "Couchdogs on your network"
                color: "white"
                font.pixelSize: 40
                font.bold: true
            }
            Text {
                text: launcher.message
                color: "#9aa4b2"
                font.pixelSize: 22
                visible: launcher.message !== ""
            }
            ListView {
                id: serverList
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 8
                focus: true
                model: launcher.serverNames
                highlight: Rectangle { color: "#24313f"; radius: 8 }
                delegate: Button {
                    width: serverList.width
                    flat: true
                    text: modelData
                    font.pixelSize: 30
                    onClicked: launcher.pickServer(index)
                    // arrows bubble up to the ListView when unhandled here
                    Keys.onPressed: (event) => {
                        if (event.key === Qt.Key_Up || event.key === Qt.Key_Down)
                            event.accepted = false
                    }
                }
                Keys.onReturnPressed: (event) => {
                    if (currentIndex >= 0)
                        launcher.pickServer(currentIndex)
                }
                Component.onCompleted: currentIndex = count > 0 ? 0 : -1
                onCountChanged: {
                    if (currentIndex < 0 && count > 0)
                        currentIndex = 0
                    if (count > 0)
                        forceActiveFocus()
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                TextField {
                    id: addressField
                    Layout.fillWidth: true
                    placeholderText: "Address"
                    color: "white"
                    font.pixelSize: 26
                }
                Button {
                    text: "Add by address"
                    font.pixelSize: 26
                    onClicked: launcher.addByAddress(addressField.text)
                }
            }
            Component.onCompleted: serverList.forceActiveFocus()
        }
    }

    // --- Pairing -----------------------------------------------------------

    Component {
        id: pairingScreen
        Item {
            anchors.fill: parent
            focus: true
            Keys.onEscapePressed: launcher.back()
            Column {
                anchors.centerIn: parent
                spacing: 24
                Text {
                    text: "Enter " + launcher.pin + " on your Couchdogs home"
                    color: "white"
                    font.pixelSize: 44
                    font.bold: true
                }
                Text {
                    text: "Approve it on the TV, on any Couchdogs home, or on the LAN page. Press B or Esc to go back."
                    color: "#9aa4b2"
                    font.pixelSize: 22
                }
            }
        }
    }

    // --- Countdown ---------------------------------------------------------

    Component {
        id: countdownScreen
        Item {
            anchors.fill: parent
            focus: true
            // A click anywhere cancels, as B and Esc do.
            MouseArea { anchors.fill: parent; onClicked: launcher.back() }
            Keys.onEscapePressed: launcher.back()
            Column {
                anchors.centerIn: parent
                spacing: 24
                Text {
                    text: "Opening Couchdogs on " + launcher.serverName
                    color: "white"
                    font.pixelSize: 48
                    font.bold: true
                }
                Text {
                    text: "Starting in a moment. Press B, Esc or click to stop."
                    color: "#9aa4b2"
                    font.pixelSize: 22
                }
            }
        }
    }

    // --- After the stream ---------------------------------------------------

    Component {
        id: afterStreamScreen
        ListView {
            id: afterActions
            anchors.centerIn: parent
            width: 520
            height: 4 * 76
            clip: true
            spacing: 8
            focus: true
            model: ["Reconnect", "Change server", "Open Moonlight", "Quit"]
            highlight: Rectangle { color: "#24313f"; radius: 8 }
            delegate: Button {
                width: afterActions.width
                flat: true
                text: modelData
                font.pixelSize: 30
                onClicked: root.afterAction(index)
                Keys.onPressed: (event) => {
                    if (event.key === Qt.Key_Up || event.key === Qt.Key_Down)
                        event.accepted = false
                }
            }
            Keys.onReturnPressed: root.afterAction(currentIndex)
            Component.onCompleted: { currentIndex = 0; forceActiveFocus() }
        }
    }

    // --- A failed pair -----------------------------------------------------

    Component {
        id: errorScreen
        ColumnLayout {
            anchors.centerIn: parent
            spacing: 28
            Text {
                text: "Pairing did not work"
                color: "white"
                font.pixelSize: 44
                font.bold: true
                Layout.alignment: Qt.AlignHCenter
            }
            Text {
                text: launcher.reason !== "" ? launcher.reason : "Try again in a moment."
                color: "#9aa4b2"
                font.pixelSize: 24
                horizontalAlignment: Text.AlignHCenter
                Layout.alignment: Qt.AlignHCenter
                Layout.maximumWidth: 800
                wrapMode: Text.Wrap
            }
            Button {
                text: "Try again"
                font.pixelSize: 28
                Layout.alignment: Qt.AlignHCenter
                onClicked: launcher.retry()
                Component.onCompleted: forceActiveFocus()
            }
        }
    }
}
