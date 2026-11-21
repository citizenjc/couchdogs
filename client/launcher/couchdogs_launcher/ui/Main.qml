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

    // Back from a stream: take the keyboard again, or arrows and Esc would
    // go to whatever window had it during the stream.
    onVisibleChanged: if (visible) { raise(); requestActivate() }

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
        // A Loader is a focus scope: without this, a screen's own
        // focus: true never becomes active focus, and Esc / B would do
        // nothing on the countdown and PIN screens.
        focus: true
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

    // Qt buttons click on Space only; the pad's A arrives as Return.
    component PadButton: Button {
        font.pixelSize: 28
        Keys.onReturnPressed: clicked()
        Keys.onEnterPressed: clicked()
    }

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
            RowLayout {
                spacing: 16
                Layout.alignment: Qt.AlignHCenter
                PadButton {
                    id: chooseButton
                    text: "Choose Moonlight..."
                    onClicked: moonlightDialog.open()
                    KeyNavigation.right: getButton
                    Component.onCompleted: forceActiveFocus()
                }
                PadButton {
                    id: getButton
                    text: "Get Moonlight"
                    onClicked: Qt.openUrlExternally("https://moonlight-stream.org")
                    KeyNavigation.left: chooseButton
                }
            }
            Text {
                text: launcher.message
                color: "#9aa4b2"
                font.pixelSize: 22
                visible: launcher.message !== ""
                Layout.alignment: Qt.AlignHCenter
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
                // Down past the last server (or with none) reaches the
                // address field; after the list had its turn at the key.
                KeyNavigation.down: addressField
                KeyNavigation.priority: KeyNavigation.AfterItem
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
                    onAccepted: launcher.addByAddress(text)
                    KeyNavigation.up: serverList
                    KeyNavigation.down: addButton
                }
                PadButton {
                    id: addButton
                    text: "Add by address"
                    font.pixelSize: 26
                    onClicked: launcher.addByAddress(addressField.text)
                    KeyNavigation.up: addressField
                    KeyNavigation.left: addressField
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
                // For the mouse; not focused, so A on the PIN screen does
                // not back out by accident.
                Button {
                    text: "Back"
                    font.pixelSize: 24
                    focusPolicy: Qt.NoFocus
                    onClicked: launcher.back()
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
            RowLayout {
                spacing: 16
                Layout.alignment: Qt.AlignHCenter
                PadButton {
                    id: retryButton
                    text: "Try again"
                    onClicked: launcher.retry()
                    KeyNavigation.right: errorBackButton
                    Keys.onEscapePressed: launcher.back()
                    Component.onCompleted: forceActiveFocus()
                }
                PadButton {
                    id: errorBackButton
                    text: "Back"
                    onClicked: launcher.back()
                    KeyNavigation.left: retryButton
                    Keys.onEscapePressed: launcher.back()
                }
            }
        }
    }
}
