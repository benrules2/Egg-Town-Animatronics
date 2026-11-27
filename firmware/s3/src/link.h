#pragma once

// WiFi + WebSocket link to the backend. Streams mic audio up while listening
// and plays reply audio as it arrives. Protocol: docs/server-spec.md.
//
// WiFi is set up from a phone: when the saved network can't be joined (or
// `openSetup` is true), the head opens a "Robo Head Setup" hotspot with a page
// to pick a network and, optionally, the server address. With no address set,
// the server is found on the LAN via mDNS (_robohead._tcp).
//
// Each head is named robo-head-<last 4 hex digits of its MAC> on the network,
// and can be updated over WiFi with ArduinoOTA under that name.
void linkBegin(bool openSetup);
// Call every loop(): services WiFi setup and the socket, and pumps audio.
void linkUpdate();

enum LinkState { LINK_SETUP, LINK_NO_WIFI, LINK_NO_SERVER, LINK_CONNECTED };
LinkState linkState();
// True while the head is listening, so a person can talk to it: connected, not
// speaking, and past the mic's settle time after a reply.
bool linkListening();
