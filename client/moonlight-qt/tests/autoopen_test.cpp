// Unit tests for the Couchdogs auto-open decision logic
// (app/couchdogs/autoopen.h). Plain asserts, no framework and no Qt,
// so tests/run.sh can build it with a bare C++ compiler against any
// moonlight-qt source tree that contains the header.

#include "couchdogs/autoopen.h"

#include <cassert>
#include <cstdio>
#include <string>
#include <vector>

static HostView host(const char* uuid, bool online, bool paired, int couchdogs)
{
    return HostView{ std::string(uuid), online, paired, couchdogs };
}

int main()
{
    // parseCouchdogsMarker: absent, empty, non-numeric, zero and
    // negative markers all mean "not a Couchdogs server".
    assert(parseCouchdogsMarker("") == 0);
    assert(parseCouchdogsMarker("abc") == 0);
    assert(parseCouchdogsMarker("0") == 0);
    assert(parseCouchdogsMarker("-1") == 0);
    assert(parseCouchdogsMarker("1") == 1);
    assert(parseCouchdogsMarker("2") == 2);

    // hostShouldShow: the host page shows Couchdogs servers, paired
    // hosts and hosts added by hand; a LAN host that is none of those
    // is hidden, and a hidden host appears once it gets the mark.
    assert(!hostShouldShow(0, false, false));  // found on the LAN only
    assert(hostShouldShow(1, false, false));   // ... then its mark arrives
    assert(hostShouldShow(1, true, false));    // Couchdogs, paired
    assert(hostShouldShow(0, true, false));    // paired ordinary host
    assert(hostShouldShow(0, false, true));    // added by hand
    assert(hostShouldShow(0, true, true));

    // The default happy case: remembered host online, paired and
    // Couchdogs.
    std::vector<HostView> hosts = { host("uuid-a", true, true, 1) };

    // opensRememberedPairedOnline
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 0) == AutoOpen::Open);
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 9999) == AutoOpen::Open);

    // givesUpAtWindowEvenIfReady: past the 10 s window nothing opens,
    // not even a remembered host that is online, paired and Couchdogs.
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 10000) == AutoOpen::GiveUp);

    // waitsWhileOffline
    hosts = { host("uuid-a", false, true, 1) };
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 5000) == AutoOpen::Wait);

    // givesUpAfter10s
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 10000) == AutoOpen::GiveUp);
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 60000) == AutoOpen::GiveUp);

    // unpairedDoesNotOpen: a host that answered but is not pairable
    // will not become openable by waiting, so stop immediately.
    hosts = { host("uuid-a", true, false, 1) };
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 0) == AutoOpen::GiveUp);
    // The same goes for a remembered host that is not a Couchdogs
    // server (or stopped being one).
    hosts = { host("uuid-a", true, true, 0) };
    assert(decideAutoOpen(true, true, false, "uuid-a", hosts, 0) == AutoOpen::GiveUp);

    // matchesByUuidNotAddress: with two Couchdogs hosts, only the
    // remembered uuid opens; a uuid belonging to neither opens
    // nothing, it just waits out the window.
    hosts = { host("uuid-a", true, true, 1), host("uuid-b", true, true, 2) };
    assert(decideAutoOpen(true, true, false, "uuid-b", hosts, 1000) == AutoOpen::Open);
    assert(decideAutoOpen(true, true, false, "uuid-other", hosts, 1000) == AutoOpen::Wait);
    assert(decideAutoOpen(true, true, false, "uuid-other", hosts, 10000) == AutoOpen::GiveUp);

    // offWhenDisabled
    hosts = { host("uuid-a", true, true, 1) };
    assert(decideAutoOpen(false, true, false, "uuid-a", hosts, 0) == AutoOpen::Off);

    // offWhenNotColdStart (e.g. the GUI returned from a stream)
    assert(decideAutoOpen(true, false, false, "uuid-a", hosts, 0) == AutoOpen::Off);

    // noSecondAttemptInProcess
    assert(decideAutoOpen(true, true, true, "uuid-a", hosts, 0) == AutoOpen::Off);

    // offWithoutRememberedUuid (first open, nothing streamed yet)
    assert(decideAutoOpen(true, true, false, "", hosts, 0) == AutoOpen::Off);

    std::puts("autoopen_test: all cases passed");
    return 0;
}
