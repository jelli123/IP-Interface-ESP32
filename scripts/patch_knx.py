"""Patches six spots in the KNX stack.

1. Tunnel routing for cEMI management responses
-----------------------------------------------

Symptom: the ETS connection manager cannot assign tunnel addresses. It reads
PID_ADDITIONAL_INDIVIDUAL_ADDRESSES, never gets an answer and reports a
timeout - although the device answered.

Cause: IpDataLinkLayer picks the tunnel for a response by matching
frame.destinationAddress(). A cEMI management frame carries no addresses at
all, so that call reads whatever sits at the address offset of an L_Data
frame. For a M_PropRead.con it lands on the start index, which ETS sets to 0
when it asks how many elements the property has. An unused tunnel slot also
holds address 0, so the loop matches a closed channel and the answer is sent
to 0.0.0.0. Visible in the log as a reply without the preceding
"Found config Channel":

    M_PropRead_req: ObjType: 11 ObjInst: 1 PropId: 53 NoE: 1 startIdx: 0
    Send to Channel: 0

Fix: skip slots with ChannelId 0. The group address branches of the same two
functions already do exactly that; only the individual address branches were
missing it.

2. Optional unfiltered routing
------------------------------

RouterObject::isGroupAddressInFilterTable() answers "not in the table" for
every address until an ETS download has set the load state, so an
unprogrammed coupler forwards no group telegram at all. That is correct per
spec, but it makes the device useless as a plain TP-to-IP gateway without a
product database - and it is a useful override even with one, for
commissioning. The firmware exposes it as a setting; here the hook is put in
place.

Both patched here rather than in a fork so that `lib_deps` can keep tracking
upstream. Remove once upstream carries them.
"""

import hashlib
import os
import shutil
import sys

Import("env")  # noqa: F821  (injected by SCons)


def check_patch_stamp():
    """
    Refuse to build against a library patched by a different version of this
    script.

    Every patch below finds its anchor once and replaces it. Afterwards the
    anchor is gone, so a *changed* patch silently does nothing and the build
    keeps using the old instrumentation - which cost a full round of testing
    against a firmware that did not contain the fix under test.

    Comparing a hash of this file against a stamp next to the library catches
    that. The library is removed so the next run starts from a clean copy;
    doing it in-place would not help, because PlatformIO has already resolved
    the dependency for this build.
    """
    knx_dir = os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx",
    )

    if not os.path.isdir(knx_dir):
        return

    # __file__ does not exist in a SCons script, so take the known location.
    script = os.path.join(env["PROJECT_DIR"], "scripts", "patch_knx.py")  # noqa: F821

    if not os.path.isfile(script):
        return

    with open(script, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()

    stamp = os.path.join(knx_dir, ".sbip-patch-stamp")

    if os.path.isfile(stamp):
        with open(stamp, "r", encoding="utf-8") as handle:
            if handle.read().strip() == digest:
                return

        shutil.rmtree(knx_dir, ignore_errors=True)
        sys.stderr.write(
            "\npatch_knx.py: the KNX library was patched by an older version "
            "of this script.\nIt has been removed - run the build again and "
            "PlatformIO will fetch and patch a fresh copy.\n\n"
        )
        env.Exit(1)  # noqa: F821

    with open(stamp, "w", encoding="utf-8") as handle:
        handle.write(digest)


check_patch_stamp()

TARGET = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx",
    "src",
    "knx",
    "ip_data_link_layer.cpp",
)

ROUTER = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx",
    "src",
    "knx",
    "router_object.cpp",
)

MARKER = "// sbip: only an established channel can receive a response"

LOOP_HEAD = "    {\n"

GUARD = (
    LOOP_HEAD
    + "        " + MARKER + "\n"
    + "        if (tunnels[i].ChannelId == 0)\n"
    + "            continue;\n"
    + "\n"
)

# Both loops open the same way and differ only in which address they compare
# first, so each anchor stays unique within the file.
ANCHORS = (
    LOOP_HEAD + "        if (tunnels[i].IndividualAddress == frame.sourceAddress())",
    LOOP_HEAD + "        if (tunnels[i].IndividualAddress == frame.destinationAddress())",
)


def patch():
    if not os.path.isfile(TARGET):
        # Nothing to do for an environment that pulls no KNX stack.
        return

    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if MARKER in source:
        return

    patched = source
    for anchor in ANCHORS:
        if patched.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, tunnel routing fix NOT "
                "applied - check whether upstream fixed it:\n  %s\n" % anchor
            )
            return
        patched = patched.replace(anchor, GUARD + anchor[len(LOOP_HEAD):])

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(patched)

    print("patch_knx.py: tunnel routing fix applied to ip_data_link_layer.cpp")


# --------------------------------------------------------------------------
# 2. Optional unfiltered routing
# --------------------------------------------------------------------------

ROUTER_MARKER = "// sbip: firmware override, see KnxLink::routeUnfiltered()"

ROUTER_OLD = (
    "bool RouterObject::isGroupAddressInFilterTable(uint16_t groupAddress)\n"
    "{\n"
    "    if (loadState() != LS_LOADED)\n"
    "        return false;\n"
)

ROUTER_NEW = (
    ROUTER_MARKER + "\n"
    "bool sbipRouteUnfiltered = false;\n"
    "\n"
    "bool RouterObject::isGroupAddressInFilterTable(uint16_t groupAddress)\n"
    "{\n"
    "    // Deliberately ahead of the load state check: the switch means\n"
    "    // \"forward everything\", and a downloaded filter table is exactly the\n"
    "    // case where the user needs to be able to say that. Without an ETS\n"
    "    // download there is no table at all, which per spec would block every\n"
    "    // group telegram - the same switch covers that too.\n"
    "    if (sbipRouteUnfiltered)\n"
    "        return true;\n"
    "\n"
    "    if (loadState() != LS_LOADED)\n"
    "        return false;\n"
)


def patch_router():
    if not os.path.isfile(ROUTER):
        return

    with open(ROUTER, "r", encoding="utf-8") as handle:
        source = handle.read()

    if ROUTER_MARKER in source:
        return

    if source.count(ROUTER_OLD) != 1:
        sys.stderr.write(
            "patch_knx.py: filter table guard not found, unfiltered routing NOT "
            "available - the setting will have no effect\n"
        )
        return

    with open(ROUTER, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(ROUTER_OLD, ROUTER_NEW))

    print("patch_knx.py: unfiltered routing hook applied to router_object.cpp")


patch()
patch_router()


# --------------------------------------------------------------------------
# 3. Manufacturer specific properties a foreign load procedure may write
# --------------------------------------------------------------------------

IPPARAM = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx",
    "src",
    "knx",
    "ip_parameter_object.cpp",
)

IPPARAM_MARKER = ("// sbip: manufacturer specific, written by some products' "
                  "load procedures")

IPPARAM_ANCHOR = (
    "        new DataProperty(PID_IP_ASSIGNMENT_METHOD, true, PDT_UNSIGNED_CHAR, 1,"
    " ReadLv3 | WriteLv3),\n"
)

# Property ids from 200 up are the manufacturer's own by definition, and a
# product's load procedure may write them:
#     <LdCtrlWriteProp ObjType="11" PropId="204" Verify="false" />
#     <LdCtrlWriteProp ObjType="11" PropId="209" Verify="false" />
# Such a write goes to a property the stack does not have, the device answers
# with zero elements and the download stops there. 204 and 209 are the two
# that turned up on mask 091A routers, so they exist here - what goes in them
# is nobody's business but the vendor's, and Verify="false" means ETS never
# reads them back. Declared as byte arrays so any length fits.
#
# This is what the knxprod check in the dashboard reports on: it names every
# property a load procedure writes that this stack does not have, before the
# download runs into it. Nothing here emulates a particular product - the
# identity for that comes from the knxprod the user loads, see
# src/knx_identity.cpp.
IPPARAM_EXTRA = (
    "        " + IPPARAM_MARKER + "\n"
    "        new DataProperty((PropertyID)204, true, PDT_UNSIGNED_CHAR, 16,"
    " ReadLv3 | WriteLv3),\n"
    "        new DataProperty((PropertyID)209, true, PDT_UNSIGNED_CHAR, 16,"
    " ReadLv3 | WriteLv3),\n"
)


def patch_ipparam():
    if not os.path.isfile(IPPARAM):
        return

    with open(IPPARAM, "r", encoding="utf-8") as handle:
        source = handle.read()

    # Checked on the code, not on the comment: a copy patched by an older
    # revision of this script carries the properties but an older marker, and
    # inserting them a second time is a silent duplicate.
    if "(PropertyID)204" in source:
        return

    if source.count(IPPARAM_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor for the manufacturer properties not found, "
            "a download that writes ObjType 11 PropId 204/209 will fail\n"
        )
        return

    with open(IPPARAM, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(IPPARAM_ANCHOR, IPPARAM_ANCHOR + IPPARAM_EXTRA))

    print("patch_knx.py: manufacturer properties added to ip_parameter_object.cpp")


patch_ipparam()


# --------------------------------------------------------------------------
# 4. Uninitialised IpParameterObject pointer in DataLinkLayer
# --------------------------------------------------------------------------

DLL_H = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx", "src", "knx", "data_link_layer.h",
)

DLL_C = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx", "src", "knx", "data_link_layer.cpp",
)

DLL_MARKER = "// sbip: never assigned by the library, see scripts/patch_knx.py"

DLL_H_OLD = "        IpParameterObject* _ipParameters;"
DLL_H_NEW = (
    "        " + DLL_MARKER + "\n"
    "        IpParameterObject* _ipParameters = nullptr;"
)

DLL_C_OLD = (
    "    uint8_t numAddresses = 0;\n"
    "    uint16_t* addresses = _ipParameters->additionalIndivualAddresses(numAddresses);\n"
)
DLL_C_NEW = (
    "    // sbip: DataLinkLayer::_ipParameters is declared, never assigned and\n"
    "    // shadowed by a reference of the same name in IpDataLinkLayer. The\n"
    "    // setter ipParameterObject() has no definition and no caller, so this\n"
    "    // dereferenced a wild pointer as soon as the TP layer forwarded a\n"
    "    // unicast frame - LoadProhibited in InterfaceObject::property().\n"
    "    // Answering \"not a tunnel address\" only disables an optimisation:\n"
    "    // the frame goes to TP1 as it would without KNX_TUNNELING.\n"
    "    if (_ipParameters == nullptr)\n"
    "        return false;\n"
    "\n"
    "    uint8_t numAddresses = 0;\n"
    "    uint16_t* addresses = _ipParameters->additionalIndivualAddresses(numAddresses);\n"
)


def patch_datalinklayer():
    for path, old, new in ((DLL_H, DLL_H_OLD, DLL_H_NEW),
                           (DLL_C, DLL_C_OLD, DLL_C_NEW)):
        if not os.path.isfile(path):
            return

        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()

        if DLL_MARKER in source or "sbip: DataLinkLayer::_ipParameters" in source:
            continue

        if source.count(old) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor not found in %s, the wild pointer in "
                "isTunnelingPA() is NOT guarded\n" % os.path.basename(path)
            )
            return

        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source.replace(old, new))

        print("patch_knx.py: null guard applied to %s" % os.path.basename(path))


patch_datalinklayer()


# --------------------------------------------------------------------------
# 5. Tunnel addresses read from a buffer that has already gone out of scope
# --------------------------------------------------------------------------

SCOPE_MARKER = "// sbip: addrbuffer dies with this block"

SCOPE_OLD = (
    "        uint8_t count = KNX_TUNNELING;\n"
    "        _ipParameters.writeProperty(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES, 1,"
    " addrbuffer, count);\n"
)

SCOPE_NEW = (
    SCOPE_OLD
    + "\n"
    + "        " + SCOPE_MARKER + ", but `addresses` is read\n"
    "        // after it. The values just went into the property, so point at\n"
    "        // its own storage rather than at a dead stack frame.\n"
    "        addresses = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
)


def patch_scope():
    if not os.path.isfile(TARGET):
        return

    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if SCOPE_MARKER in source:
        return

    if source.count(SCOPE_OLD) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor for the tunnel address buffer not found, the "
            "use-after-scope on the first connection is NOT fixed\n"
        )
        return

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(SCOPE_OLD, SCOPE_NEW))

    print("patch_knx.py: use-after-scope fixed in ip_data_link_layer.cpp")


patch_scope()


# --------------------------------------------------------------------------
# 6. Bus monitor hook
# --------------------------------------------------------------------------
#
# The stack has no way to hand a telegram out. KNX_ACTIVITYCALLBACK comes
# closest, but its callback carries a direction and a network index and no
# frame at all - enough to count bus load, not to show one.
#
# Three call sites cover everything that crosses a medium:
#
#   frameReceived()         one frame in, on whichever layer received it
#   sendTelegram()          one frame out, just before it reaches the medium
#   dataRequestFromTunnel() a frame handed to us over a tunnel
#
# The third needs the suppression flag: it calls frameReceived() for local
# delivery, which without it would log an IP-side telegram as a TP reception.
#
# Both symbols are defined in src/bus_monitor.cpp, not here. A patch that no
# longer applies then costs the monitor its input, not the build - and the
# CPPDEFINES below tells the firmware which of the two happened.

MON_MARKER = "// sbip: bus monitor, defined in src/bus_monitor.cpp"

MON_DECL = (
    MON_MARKER + "\n"
    "extern void (*sbipMonitorHook)(uint8_t side, bool outgoing,\n"
    "                               const uint8_t* cemi, uint16_t length);\n"
    "extern bool sbipMonitorSuppress;\n"
    "\n"
)

MON_ANCHOR_DECL = "void DataLinkLayerCallbacks::activity(uint8_t info)\n"

MON_ANCHOR_RX = (
    "void DataLinkLayer::frameReceived(CemiFrame& frame)\n"
    "{\n"
    "    AckType ack = frame.ack();\n"
)

MON_NEW_RX = (
    "void DataLinkLayer::frameReceived(CemiFrame& frame)\n"
    "{\n"
    "    if (sbipMonitorHook && !sbipMonitorSuppress)\n"
    "        sbipMonitorHook(_networkLayerEntity.getEntityIndex(), false,\n"
    "                        frame.data(), frame.totalLenght());\n"
    "\n"
    "    AckType ack = frame.ack();\n"
)

MON_ANCHOR_TX = (
    "    if (sendTheFrame)\n"
    "        success = sendFrame(frame);\n"
)

MON_NEW_TX = (
    "    if (sendTheFrame)\n"
    "    {\n"
    "        if (sbipMonitorHook)\n"
    "            sbipMonitorHook(_networkLayerEntity.getEntityIndex(), true,\n"
    "                            frame.data(), frame.totalLenght());\n"
    "\n"
    "        success = sendFrame(frame);\n"
    "    }\n"
)

MON_ANCHOR_TUNNEL = (
    "    // Send to local stack ( => cemiServer for potential other tunnel and"
    " network layer for routing)\n"
    "    frameReceived(frame);\n"
)

MON_NEW_TUNNEL = (
    "    // sbip: side 2 = handed over by a tunnel client. Neither IP nor TP\n"
    "    // is honest here - it arrives over IP but is delivered on the layer\n"
    "    // the cEMI server sits on, which bau091A.cpp sets to the TP one.\n"
    "    if (sbipMonitorHook)\n"
    "        sbipMonitorHook(2, false, frame.data(), frame.totalLenght());\n"
    "\n"
    "    // Send to local stack ( => cemiServer for potential other tunnel and"
    " network layer for routing)\n"
    "    sbipMonitorSuppress = true;\n"
    "    frameReceived(frame);\n"
    "    sbipMonitorSuppress = false;\n"
)

MON_ANCHOR_TUN_TX = (
    "    _platform.sendBytesUniCast(tunnel->IpAddress, tunnel->PortData,"
    " req.data(), req.totalLength());\n"
)

MON_NEW_TUN_TX = (
    "    // sbip: side 2 = tunnel. Without this the monitor shows everything\n"
    "    // the coupler emits but not what actually reaches a tunnel client,\n"
    "    // which is the one thing that matters when ETS sees nothing.\n"
    "    if (sbipMonitorHook)\n"
    "        sbipMonitorHook(2, true, frame.data(), frame.totalLenght());\n"
    "\n"
    "    if (!_platform.sendBytesUniCast(tunnel->IpAddress, tunnel->PortData,"
    " req.data(), req.totalLength()))\n"
    "        println(\"sbip: sending to the tunnel failed\");\n"
)

MON_EDITS = (
    (MON_ANCHOR_DECL, MON_DECL + MON_ANCHOR_DECL),
    (MON_ANCHOR_RX, MON_NEW_RX),
    (MON_ANCHOR_TX, MON_NEW_TX),
    (MON_ANCHOR_TUNNEL, MON_NEW_TUNNEL),
)


def patch_monitor():
    """@return True when the firmware may rely on the hook."""
    if not os.path.isfile(DLL_C):
        return False

    with open(DLL_C, "r", encoding="utf-8") as handle:
        source = handle.read()

    if MON_MARKER in source:
        return True

    patched = source
    for anchor, replacement in MON_EDITS:
        if patched.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, the bus monitor gets NO "
                "telegrams - check whether upstream changed data_link_layer.cpp:"
                "\n  %s\n" % anchor.strip().splitlines()[0]
            )
            return False
        patched = patched.replace(anchor, replacement)

    with open(DLL_C, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(patched)

    print("patch_knx.py: bus monitor hook applied to data_link_layer.cpp")
    return True


def patch_monitor_tunnel_tx():
    """The one direction data_link_layer.cpp cannot see."""
    if not os.path.isfile(TARGET):
        return

    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if "sbip: side 2 = tunnel" in source:
        return

    if source.count(MON_ANCHOR_TUN_TX) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, telegrams sent to a tunnel "
            "stay invisible in the bus monitor:\n  %s\n"
            % MON_ANCHOR_TUN_TX.strip()
        )
        return

    patched = source.replace(MON_ANCHOR_TUN_TX, MON_NEW_TUN_TX)

    # The declaration lives in data_link_layer.cpp; this file needs its own.
    patched = patched.replace(
        "void IpDataLinkLayer::sendFrameToTunnel(",
        MON_DECL + "void IpDataLinkLayer::sendFrameToTunnel(",
        1,
    )

    # Say why the ETS bus monitor stays empty. The stack only speaks
    # TUNNEL_LINKLAYER and turns down a busmonitor connection - silently,
    # because the explanation sits behind KNX_LOG_TUNNELING.
    layer_anchor = (
        "        //We only support 0x02!\n"
        "#ifdef KNX_LOG_TUNNELING\n"
        '        println("Only LinkLayer ist supported!");\n'
        "#endif\n"
    )

    if patched.count(layer_anchor) == 1:
        patched = patched.replace(
            layer_anchor,
            "        //We only support 0x02!\n"
            '        println("sbip: tunnel refused - only LinkLayer is '
            'supported, the ETS bus monitor cannot work over this device");\n',
        )

    # A reply that finds no tunnel is dropped without a word, which is
    # indistinguishable from never having been generated. Same treatment.
    patched = with_drop_log(patched)

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(patched)

    print("patch_knx.py: tunnel transmit hook applied to ip_data_link_layer.cpp")


DROP_MARKER = "sbip: no tunnel to take the "

DROP_ANCHOR = (
    "    if (tun == nullptr)\n"
    "    {\n"
    "#ifdef KNX_LOG_TUNNELING\n"
    '        print("Found no Tunnel for IA: ");\n'
    "        println(frame.destinationAddress(), 16);\n"
    "#endif\n"
    "        return;\n"
    "    }\n"
)

# The same block sits in dataRequestToTunnel, dataConfirmationToTunnel and
# dataIndicationToTunnel, in that order. Naming them apart is the whole point:
# a missing confirmation and a missing reply look identical from outside but
# mean very different things.
DROP_KINDS = ("request", "confirmation", "indication")


def print_address(expression):
    """Three prints, because the stack has no formatting helper."""
    return (
        "        print(" + expression + " >> 12);\n"
        '        print(".");\n'
        "        print((" + expression + " >> 8) & 0x0F);\n"
        '        print(".");\n'
        "        print(" + expression + " & 0xFF);\n"
    )


def drop_block(kind):
    return (
        "    if (tun == nullptr)\n"
        "    {\n"
        "#ifdef SBIP_KNX_TRACE\n"
        '        print("' + DROP_MARKER + kind + ' for ");\n'
        + print_address("frame.sourceAddress()") +
        '        print(" -> ");\n'
        + print_address("frame.destinationAddress()") +
        '        println(" - dropped");\n'
        "#endif\n"
        "        return;\n"
        "    }\n"
    )


# --------------------------------------------------------------------------
# Why a reply never reaches the tunnel client
# --------------------------------------------------------------------------
#
# Measured: a reply to a point-to-point request is generated (it appears as
# TP;TX in the bus monitor) but never produces a Tunnel;TX line, so
# sendFrameToTunnel() is not reached. The loop below is the only thing
# between the two, and every one of its three conditions looks like it should
# match. One of the values must therefore be different from what the log
# suggests - so print them rather than reason about them.

TRACE_MARKER = "sbip: mirror "

TRACE_ANCHOR = (
    "    KnxIpTunnelConnection* tun = nullptr;\n"
    "\n"
    "    for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "    {\n"
    "        if (tunnels[i].ChannelId == 0 || tunnels[i].IndividualAddress =="
    " frame.sourceAddress())\n"
    "            continue;\n"
)

TRACE_NEW = (
    "    KnxIpTunnelConnection* tun = nullptr;\n"
    "\n"
    "#ifdef SBIP_KNX_TRACE\n"
    '    print("' + TRACE_MARKER + '");\n'
    + print_address("frame.sourceAddress()") +
    '    print(" -> ");\n'
    + print_address("frame.destinationAddress()") +
    '    println(frame.addressType() == AddressType::GroupAddress'
    ' ? " (group)" : " (individual)");\n'
    "\n"
    "    for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "    {\n"
    '        print("  slot ");\n'
    "        print(i);\n"
    '        print(" channel 0x");\n'
    "        print(tunnels[i].ChannelId, 16);\n"
    '        print(" address ");\n'
    + print_address("tunnels[i].IndividualAddress") +
    '        println(tunnels[i].IsConfig ? " config" : " data");\n'
    "    }\n"
    "#endif\n"
    "\n"
    "    for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "    {\n"
    "        if (tunnels[i].ChannelId == 0 || tunnels[i].IndividualAddress =="
    " frame.sourceAddress())\n"
    "            continue;\n"
)


def with_drop_log(source):
    if DROP_MARKER in source or DROP_ANCHOR not in source:
        return source

    for kind in DROP_KINDS:
        source = source.replace(DROP_ANCHOR, drop_block(kind), 1)

    return source


def with_mirror_trace(source):
    # Only in dataIndicationToTunnel - that is the one with this exact loop
    # head, and the only one that carries a reply to a tunnel client.
    if TRACE_MARKER in source or source.count(TRACE_ANCHOR) != 1:
        return source
    return source.replace(TRACE_ANCHOR, TRACE_NEW)


def patch_tunnel_drop_log():
    """Runs on its own, so an already patched file still gets it."""
    if not os.path.isfile(TARGET):
        return

    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    patched = with_mirror_trace(with_drop_log(source))

    if patched == source:
        return

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(patched)

    print("patch_knx.py: KNX trace points added to ip_data_link_layer.cpp")


MONITOR_OK = patch_monitor()

if MONITOR_OK:
    patch_monitor_tunnel_tx()
    patch_tunnel_drop_log()
    env.Append(CPPDEFINES=["SBIP_MONITOR_HOOK"])  # noqa: F821


# --------------------------------------------------------------------------
# 7. Ignore routing indications that came from us
# --------------------------------------------------------------------------
#
# Symptom: ETS refuses to program the individual address with "more than one
# device in programming mode", although only this one device has it enabled.
#
# Measured with the bus monitor: the device sends its IndividualAddress_
# Response with hop count 6, and some 80 ms later reads the very same frame
# back in over the multicast socket - with hop count 4. Two decrements means
# it travelled through couplers on the way, so this is not a plain socket
# loopback. The coupler then routes our own answer on to TP, where ETS sees
# it a second time.
#
# Two independent signs that a frame is ours, both checked here:
#
#   the sender IP is our own          - a real loopback
#   the source address is our own PA  - it went around and came back
#
# Deliberately confined to the multicast receive path. An earlier attempt put
# the same test into DataLinkLayer::frameReceived(), which also covers the
# tunnel path - and a tunnelled frame has to be delivered locally no matter
# what address it carries, or ETS loses the device entirely.
#
# Byte order matters: readBytesMultiCast() runs the sender through htonl(),
# while currentIpAddress() passes on the network order that Arduino's
# IPAddress carries. Comparing them raw would never match.
#
# sbipLoopHook is defined in src/knx_link.cpp; it names the sender in the log
# so the second coupler can be found rather than guessed at.

LOOP_MARKER = "// sbip: this frame is ours - it must not go round again"

LOOP_DECL = (
    "// sbip: routing loop reporter, defined in src/knx_link.cpp\n"
    "extern void (*sbipLoopHook)(uint32_t fromIp, uint16_t source, bool ownIp);\n"
    "\n"
)

LOOP_ANCHOR_DECL = "void IpDataLinkLayer::loop()\n"

LOOP_ANCHOR = (
    "        case RoutingIndication:\n"
    "        {\n"
    "            KnxIpRoutingIndication routingIndication(buffer, len);\n"
    "            frameReceived(routingIndication.frame());\n"
    "            break;\n"
    "        }\n"
)

LOOP_NEW = (
    "        case RoutingIndication:\n"
    "        {\n"
    "            KnxIpRoutingIndication routingIndication(buffer, len);\n"
    "\n"
    "            " + LOOP_MARKER + "\n"
    "            uint32_t sbipOwnIp = _platform.currentIpAddress();\n"
    "            uint32_t sbipOwnSwapped =\n"
    "                ((sbipOwnIp & 0xFF) << 24) | ((sbipOwnIp & 0xFF00) << 8) |\n"
    "                ((sbipOwnIp >> 8) & 0xFF00) | ((sbipOwnIp >> 24) & 0xFF);\n"
    "            bool sbipFromOwnIp = (sbipOwnIp != 0) &&"
    " (remoteAddr == sbipOwnSwapped);\n"
    "            bool sbipFromOwnPa =\n"
    "                routingIndication.frame().sourceAddress() ==\n"
    "                _deviceObject.individualAddress();\n"
    "\n"
    "            if (sbipFromOwnIp || sbipFromOwnPa)\n"
    "            {\n"
    "                if (sbipLoopHook)\n"
    "                    sbipLoopHook(remoteAddr,\n"
    "                                 routingIndication.frame().sourceAddress(),\n"
    "                                 sbipFromOwnIp);\n"
    "\n"
    "                break;\n"
    "            }\n"
    "\n"
    "            frameReceived(routingIndication.frame());\n"
    "            break;\n"
    "        }\n"
)


def patch_loopback():
    if not os.path.isfile(TARGET):
        return

    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if LOOP_MARKER in source:
        return

    for anchor in (LOOP_ANCHOR_DECL, LOOP_ANCHOR):
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, the routing loop guard "
                "is NOT applied - ETS may report more than one device in "
                "programming mode:\n  %s\n" % anchor.strip().splitlines()[0]
            )
            return

    patched = source.replace(LOOP_ANCHOR_DECL, LOOP_DECL + LOOP_ANCHOR_DECL)
    patched = patched.replace(LOOP_ANCHOR, LOOP_NEW)

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(patched)

    print("patch_knx.py: routing loop guard applied to ip_data_link_layer.cpp")


patch_loopback()


# --------------------------------------------------------------------------
# 8. Ask the IP layer which addresses belong to a tunnel  -  NOT APPLIED
# --------------------------------------------------------------------------
#
# Kept as a record, deliberately switched off at the bottom of this block.
#
# Patch 4 stopped isTunnelingPA() from dereferencing a wild pointer by having
# it answer "no", which sends a reply for a tunnel client onto the TP line:
#
#     IP;RX;1.1.4;1.1.0;DeviceDescriptorRead
#     TP;TX;1.1.0;1.1.4;DeviceDescriptorResponse   <- onto the bus
#
# Answering truthfully instead makes sendTelegram() skip the TP line, on the
# assumption that the mirror into the tunnel further down would carry it. It
# does not - measured, the reply then appears nowhere at all:
#
#     IP;RX;1.1.4;1.1.0;DeviceDescriptorRead
#     (nothing)
#
# So the mirror is broken independently of this, and closing the TP path only
# removes the one route that happened to work: on this installation a second
# interface on the line picked the frame up and carried it back to ETS. Until
# the mirror is understood, the wrong path is better than no path.
#
# Do not re-enable without checking that a reply to a tunnel client actually
# produces a "Tunnel;TX" line in the bus monitor.

TUNPA_MARKER = "// sbip: ask the IP layer, which knows the open connections"

TUNPA_SRV_H_ANCHOR = "        uint16_t clientAddress() const;\n"

TUNPA_SRV_H_NEW = (
    "        uint16_t clientAddress() const;\n"
    "        // sbip: reaches IpDataLinkLayer::isTunnelAddress()\n"
    "        bool isTunnelAddress(uint16_t pa);\n"
)

TUNPA_SRV_C_ANCHOR = "void CemiServer::dataIndicationToTunnel(CemiFrame& frame)\n"

TUNPA_SRV_C_NEW = (
    "bool CemiServer::isTunnelAddress(uint16_t pa)\n"
    "{\n"
    "    // sbip: the primary layer is the IP one, and only it keeps the\n"
    "    // table of open tunnel connections.\n"
    "    return (_dataLinkLayerPrimary != nullptr) &&\n"
    "           _dataLinkLayerPrimary->isTunnelAddress(pa);\n"
    "}\n"
    "\n"
    "void CemiServer::dataIndicationToTunnel(CemiFrame& frame)\n"
)

TUNPA_DLL_ANCHOR = (
    "    if (_ipParameters == nullptr)\n"
    "        return false;\n"
)

TUNPA_DLL_NEW = (
    "    if (_ipParameters == nullptr)\n"
    "    {\n"
    "        " + TUNPA_MARKER + "\n"
    "        // Answering \"no\" here sends replies for a tunnel client onto\n"
    "        // the TP line instead, where ETS never sees them.\n"
    "        return (_cemiServer != nullptr) && _cemiServer->isTunnelAddress(pa);\n"
    "    }\n"
)


def patch_tunnel_pa():
    knx_dir  = os.path.dirname(DLL_C)
    server_h = os.path.join(knx_dir, "cemi_server.h")
    server_c = os.path.join(knx_dir, "cemi_server.cpp")

    for path in (server_h, server_c, DLL_C):
        if not os.path.isfile(path):
            return

    with open(DLL_C, "r", encoding="utf-8") as handle:
        if TUNPA_MARKER in handle.read():
            return

    edits = ((server_h, TUNPA_SRV_H_ANCHOR, TUNPA_SRV_H_NEW),
             (server_c, TUNPA_SRV_C_ANCHOR, TUNPA_SRV_C_NEW),
             (DLL_C,    TUNPA_DLL_ANCHOR,   TUNPA_DLL_NEW))

    for path, anchor, _ in edits:
        with open(path, "r", encoding="utf-8") as handle:
            if handle.read().count(anchor) != 1:
                sys.stderr.write(
                    "patch_knx.py: anchor no longer unique, replies to a "
                    "tunnel client go to TP instead of the tunnel:\n  %s\n"
                    % anchor.strip().splitlines()[0]
                )
                return

    for path, anchor, replacement in edits:
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source.replace(anchor, replacement))

    print("patch_knx.py: tunnel address lookup restored")


# Switched off, see the block above.
# patch_tunnel_pa()


# --------------------------------------------------------------------------
# 9. Retry a UDP frame the WiFi stack refused
# --------------------------------------------------------------------------
#
# Found by an observation that makes no sense for a logic error: with the
# trace build the ETS can write the individual address and download the
# application, without it the same operations fail. Tracing slows the send
# path down, and that is the whole difference.
#
# Esp32Platform::sendBytesUniCast() reported a failed endPacket() and then
# returned true regardless:
#
#     if (_udp.endPacket() == 0)
#         println("sendBytesUniCast endPacket fail");
#     ...
#     return true;
#
# So a frame the WiFi driver refused - its transmit buffers run dry when
# telegrams follow each other closely - was silently gone, and no caller
# could react. The message does appear in the logs of this project, right
# after the radio comes up and, less visibly, in the middle of a download.
#
# Retrying is enough. The pause stays below the TP-UART's acknowledge window
# (1.4 ms) because this runs on the main task, next to knx.loop() - and it
# only ever happens on the failing path.

UDP_MARKER = "// sbip: the WiFi transmit buffers run dry under a burst"

UDP_ANCHOR = (
    "    if (_udp.beginPacket(ucastaddr, port) == 1)\n"
    "    {\n"
    "        _udp.write(buffer, len);\n"
    "\n"
    "        if (_udp.endPacket() == 0)\n"
    '            println("sendBytesUniCast endPacket fail");\n'
    "    }\n"
    "    else\n"
    '        println("sendBytesUniCast beginPacket fail");\n'
    "\n"
    "    return true;\n"
)

UDP_NEW = (
    "    " + UDP_MARKER + "\n"
    "    // and endPacket() then fails. Returning true regardless lost the\n"
    "    // frame without anyone noticing - a tunnel client just never got\n"
    "    // its answer.\n"
    "    for (uint8_t sbipTry = 0; sbipTry < 3; sbipTry++)\n"
    "    {\n"
    "        if (sbipTry > 0)\n"
    "            delayMicroseconds(400);\n"
    "\n"
    "        if (_udp.beginPacket(ucastaddr, port) != 1)\n"
    "            continue;\n"
    "\n"
    "        _udp.write(buffer, len);\n"
    "\n"
    "        if (_udp.endPacket() != 0)\n"
    "            return true;\n"
    "    }\n"
    "\n"
    '    println("sbip: a unicast frame was refused three times and is lost");\n'
    "    return false;\n"
)


def patch_udp_retry():
    platform_c = os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx",
        "src",
        "esp32_platform.cpp",
    )

    if not os.path.isfile(platform_c):
        return

    with open(platform_c, "r", encoding="utf-8") as handle:
        source = handle.read()

    if UDP_MARKER in source:
        return

    if source.count(UDP_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, a UDP frame the WiFi "
            "driver refuses stays lost - tunnel clients will miss answers "
            "under load:\n  %s\n" % UDP_ANCHOR.strip().splitlines()[0]
        )
        return

    with open(platform_c, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(UDP_ANCHOR, UDP_NEW))

    print("patch_knx.py: UDP unicast retry applied to esp32_platform.cpp")


patch_udp_retry()


# --------------------------------------------------------------------------
# 9b. The same for the routing multicast
# --------------------------------------------------------------------------
#
# Patch 9 covered the tunnel. sendBytesMultiCast() had the same flaw in an
# even quieter form - it did not look at endPacket() at all:
#
#     _udp.beginMulticastPacket();
#     _udp.write(buffer, len);
#     _udp.endPacket();
#     return true;
#
# Found with ETS downloading over KNXnet/IP routing while the dashboard's bus
# monitor was open. The monitor streamed its window every one and a half
# seconds, that filled the transmit buffers, and the answers to ETS were
# refused by sendto(). The bus monitor still listed them as sent - its hook
# runs before sendFrame() - and the refusal went to log_e() on the serial
# port only, so nothing in the dashboard showed it. ETS waited for an answer
# that never left and gave up: "device not reachable".
#
# Same remedy, same pause, and the loss now reaches the log.

MCAST_MARKER = "// sbip: the multicast is refused under a burst as well"

MCAST_ANCHOR = (
    "bool Esp32Platform::sendBytesMultiCast(uint8_t* buffer, uint16_t len)\n"
    "{\n"
    "    //printHex(\"<- \",buffer, len);\n"
    "    _udp.beginMulticastPacket();\n"
    "    _udp.write(buffer, len);\n"
    "    _udp.endPacket();\n"
    "    return true;\n"
    "}\n"
)

MCAST_NEW = (
    "bool Esp32Platform::sendBytesMultiCast(uint8_t* buffer, uint16_t len)\n"
    "{\n"
    "    " + MCAST_MARKER + "\n"
    "    // - see patch 9b in scripts/patch_knx.py.\n"
    "    for (uint8_t sbipTry = 0; sbipTry < 3; sbipTry++)\n"
    "    {\n"
    "        if (sbipTry > 0)\n"
    "            delayMicroseconds(400);\n"
    "\n"
    "        if (_udp.beginMulticastPacket() != 1)\n"
    "            continue;\n"
    "\n"
    "        _udp.write(buffer, len);\n"
    "\n"
    "        if (_udp.endPacket() != 0)\n"
    "            return true;\n"
    "    }\n"
    "\n"
    '    println("sbip: a multicast frame was refused three times and is lost");\n'
    "    return false;\n"
    "}\n"
)


def patch_mcast_retry():
    platform_c = os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx",
        "src",
        "esp32_platform.cpp",
    )

    if not os.path.isfile(platform_c):
        return

    with open(platform_c, "r", encoding="utf-8") as handle:
        source = handle.read()

    if MCAST_MARKER in source:
        return

    if source.count(MCAST_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, a multicast frame the "
            "network driver refuses stays lost - ETS over routing will miss "
            "answers under load:\n  %s\n" % MCAST_ANCHOR.strip().splitlines()[0]
        )
        return

    with open(platform_c, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(MCAST_ANCHOR, MCAST_NEW))

    print("patch_knx.py: UDP multicast retry applied to esp32_platform.cpp")


patch_mcast_retry()


# --------------------------------------------------------------------------
# 10. Reach devices outside our own line while unprogrammed
# --------------------------------------------------------------------------
#
# Without an ETS download the device carries the default address 15.15.0, and
# a coupler filters by line:
#
#     if (_couplerType == LineCoupler && srcIfIndex == kPrimaryIfIndex)
#         if (ZS != ownSNA)
#             return false;              // IGNORE_TOTALLY
#
# A request for 1.1.3 does not belong to 15.15.x, so it is thrown away and
# reading device information over TP fails. Correct for a coupler, useless
# for what this device is before it is programmed: a plain IP interface, which
# has to pass everything through.
#
# Same switch as for group addresses (patch 2), same reasoning - it is on
# whenever no filter table has been downloaded, and can be forced on.

PHYS_MARKER = "// sbip: an unprogrammed device is an interface, not a coupler"

PHYS_ANCHOR = (
    "bool NetworkLayerCoupler::isRoutedIndividualAddress(uint16_t"
    " individualAddress, uint8_t srcIfIndex)\n"
    "{\n"
)

PHYS_NEW = (
    "// sbip: set by RouterObject, see KnxLink::routeUnfiltered()\n"
    "extern bool sbipRouteUnfiltered;\n"
    "\n"
    "bool NetworkLayerCoupler::isRoutedIndividualAddress(uint16_t"
    " individualAddress, uint8_t srcIfIndex)\n"
    "{\n"
    "    " + PHYS_MARKER + "\n"
    "    // With the built-in address 15.15.0 the line filter below drops\n"
    "    // everything addressed to another line, so ETS cannot reach a single\n"
    "    // device on TP.\n"
    "    if (sbipRouteUnfiltered)\n"
    "        return true;\n"
    "\n"
)


def patch_physical_routing():
    coupler = os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx",
        "src",
        "knx",
        "network_layer_coupler.cpp",
    )

    if not os.path.isfile(coupler):
        return

    with open(coupler, "r", encoding="utf-8") as handle:
        source = handle.read()

    if PHYS_MARKER in source:
        return

    if source.count(PHYS_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, an unprogrammed device "
            "cannot reach anything outside line 15.15.x:\n  %s\n"
            % PHYS_ANCHOR.strip().splitlines()[0]
        )
        return

    with open(coupler, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(PHYS_ANCHOR, PHYS_NEW))

    print("patch_knx.py: unfiltered physical routing applied to "
          "network_layer_coupler.cpp")


patch_physical_routing()


# --------------------------------------------------------------------------
# 11. Put a tunnel client's frame on the bus
# --------------------------------------------------------------------------
#
# This is the one that actually broke "read device information over TP".
# DataLinkLayer::dataRequestFromTunnel() ends in sendFrame(), but three
# early returns sit in front of it, and the middle one is:
#
#     if (isRoutedPA(frame.destinationAddress()))
#         return;
#
# "Routed" means: another line owns this address, so the coupler will carry
# it and I need not put it on TP myself. isRoutedPA() answers that by
# comparing the destination against our own subnetwork address - which is
# 0xFF00 while unprogrammed. Every real address then looks foreign, and
# every ETS request left through the routing multicast instead of the bus.
#
# The recording showed exactly that: Tunnel;RX 15.15.1 -> 1.1.1 followed by
# IP;TX and no TP send at all.

ROUTEDPA_MARKER = "// sbip: an interface has no second line to hand this to"

ROUTEDPA_ANCHOR = (
    "bool DataLinkLayer::isRoutedPA(uint16_t pa)\n"
    "{\n"
    "    uint16_t ownpa = _deviceObject.individualAddress();\n"
)

ROUTEDPA_NEW = (
    "// sbip: set by RouterObject, see KnxLink::routeUnfiltered()\n"
    "extern bool sbipRouteUnfiltered;\n"
    "\n"
    "bool DataLinkLayer::isRoutedPA(uint16_t pa)\n"
    "{\n"
    "    " + ROUTEDPA_MARKER + "\n"
    "    // Unprogrammed we are 15.15.0, so the comparison below calls every\n"
    "    // real address foreign and dataRequestFromTunnel() returns before\n"
    "    // sendFrame() - the bus never sees what ETS asked for.\n"
    "    if (sbipRouteUnfiltered)\n"
    "        return false;\n"
    "\n"
    "    uint16_t ownpa = _deviceObject.individualAddress();\n"
)

# The same function is the reason the recording looked innocent: the send
# that dataRequestFromTunnel() performs goes straight to sendFrame() and
# skips sendTelegram(), where the monitor hook of patch 6 sits.

TUNTP_MARKER = "// sbip: sendFrame() skips sendTelegram() and its hook"

TUNTP_ANCHOR = (
    "    // Send to KNX medium\n"
    "    sendFrame(frame);\n"
)

TUNTP_NEW = (
    "    " + TUNTP_MARKER + "\n"
    "    // Without this line a frame handed over by ETS disappears from the\n"
    "    // recording at the moment it goes onto the bus.\n"
    "    if (sbipMonitorHook)\n"
    "        sbipMonitorHook(_networkLayerEntity.getEntityIndex(), true,\n"
    "                        frame.data(), frame.totalLenght());\n"
    "\n"
    "    // Send to KNX medium\n"
    "    sendFrame(frame);\n"
)


def patch_tunnel_to_bus():
    with open(DLL_C, "r", encoding="utf-8") as handle:
        source = handle.read()

    if ROUTEDPA_MARKER in source:
        return

    if source.count(ROUTEDPA_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, a tunnel client "
            "cannot reach any device on the bus:\n  %s\n"
            % ROUTEDPA_ANCHOR.strip().splitlines()[0]
        )
        return

    source = source.replace(ROUTEDPA_ANCHOR, ROUTEDPA_NEW)

    # Only useful once patch 6 has declared the hook.
    if "sbipMonitorHook" in source and source.count(TUNTP_ANCHOR) == 1:
        source = source.replace(TUNTP_ANCHOR, TUNTP_NEW)

    with open(DLL_C, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    print("patch_knx.py: tunnel-to-bus path opened in data_link_layer.cpp")


patch_tunnel_to_bus()


# --------------------------------------------------------------------------
# 12. Notice a tunnel client that never answers
# --------------------------------------------------------------------------
#
# A tunnelling request has to be acknowledged. The library receives the ack
# and drops it on the floor, so "ETS shows nothing" and "the frames never
# arrive" look identical from here - and that question has cost several
# rounds of testing. Counting both sides settles it.
#
# Counted per tunnel slot, as frames sent since the last acknowledgement on
# that channel. A single count for all tunnels never recovered from one
# client that had gone silent, and every ack of another client re-armed the
# warning, so it repeated with each frame sent. A new channel in the slot
# starts from zero; the warning comes once per connection, at the tenth
# frame, and names the channel and tunnel address.

ACK_MARKER = "// sbip: a client that never acknowledges is not receiving"

ACK_ANCHOR = (
    "void IpDataLinkLayer::sendFrameToTunnel(KnxIpTunnelConnection* tunnel,"
    " CemiFrame& frame)\n"
    "{\n"
)

ACK_NEW = (
    ACK_MARKER + "\n"
    "static constexpr uint16_t SBIP_TUNNEL_UNACKED_WARN = 10;\n"
    "static uint8_t sbipTunnelChannel[KNX_TUNNELING] = {};  // channel the count belongs to\n"
    "static uint16_t sbipTunnelUnacked[KNX_TUNNELING] = {}; // sent since its last ack\n"
    "\n"
    "static void sbipPrintTunnel(const KnxIpTunnelConnection& tunnel)\n"
    "{\n"
    "    print(\"channel 0x\");\n"
    "    print(tunnel.ChannelId, 16);\n"
    "    print(\", \");\n"
    "    print(tunnel.IndividualAddress >> 12);\n"
    "    print(\".\");\n"
    "    print((tunnel.IndividualAddress >> 8) & 0x0F);\n"
    "    print(\".\");\n"
    "    print(tunnel.IndividualAddress & 0xFF);\n"
    "}\n"
    "\n"
    "static void sbipTunnelSentTo(uint8_t slot, const KnxIpTunnelConnection& tunnel)\n"
    "{\n"
    "    if (slot >= KNX_TUNNELING)\n"
    "        return;\n"
    "\n"
    "    if (sbipTunnelChannel[slot] != tunnel.ChannelId)\n"
    "    {\n"
    "        sbipTunnelChannel[slot] = tunnel.ChannelId;\n"
    "        sbipTunnelUnacked[slot] = 0;\n"
    "    }\n"
    "\n"
    "    if (sbipTunnelUnacked[slot] < 0xFFFF)\n"
    "        sbipTunnelUnacked[slot]++;\n"
    "\n"
    "    if (sbipTunnelUnacked[slot] == SBIP_TUNNEL_UNACKED_WARN)\n"
    "    {\n"
    "        print(\"KNX: the tunnel client on \");\n"
    "        sbipPrintTunnel(tunnel);\n"
    "        println(\" is not acknowledging anything we send. The frames \"\n"
    "                \"leave this device, so they are lost on the way (firewall, \"\n"
    "                \"router between the subnets) or the client rejects them.\");\n"
    "    }\n"
    "}\n"
    "\n"
    "static void sbipTunnelAckedBy(uint8_t channel)\n"
    "{\n"
    "    for (uint8_t slot = 0; slot < KNX_TUNNELING; slot++)\n"
    "    {\n"
    "        if (channel == 0 || sbipTunnelChannel[slot] != channel)\n"
    "            continue;\n"
    "\n"
    "        if (sbipTunnelUnacked[slot] >= SBIP_TUNNEL_UNACKED_WARN)\n"
    "        {\n"
    "            print(\"KNX: the tunnel client on channel 0x\");\n"
    "            print(channel, 16);\n"
    "            println(\" acknowledges again\");\n"
    "        }\n"
    "        sbipTunnelUnacked[slot] = 0;\n"
    "    }\n"
    "}\n"
    "\n"
    "void IpDataLinkLayer::sendFrameToTunnel(KnxIpTunnelConnection* tunnel,"
    " CemiFrame& frame)\n"
    "{\n"
    "    sbipTunnelSentTo((uint8_t)(tunnel - tunnels), *tunnel);\n"
    "\n"
)

ACK_RX_ANCHOR = (
    "        case TunnelingAck:\n"
    "        {\n"
    "            //TOOD nothing to do now\n"
    "            //println(\"got Ack\");\n"
    "            break;\n"
    "        }\n"
)

ACK_RX_NEW = (
    "        case TunnelingAck:\n"
    "        {\n"
    "            // Header, then structure length, channel id, sequence counter, status.\n"
    "            if (len >= 8)\n"
    "                sbipTunnelAckedBy(buffer[7]);\n"
    "            break;\n"
    "        }\n"
)


def patch_tunnel_ack():
    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if ACK_MARKER in source:
        return

    for anchor in (ACK_ANCHOR, ACK_RX_ANCHOR):
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, an unresponsive "
                "tunnel client stays invisible:\n  %s\n"
                % anchor.strip().splitlines()[0]
            )
            return

    source = source.replace(ACK_ANCHOR, ACK_NEW)
    source = source.replace(ACK_RX_ANCHOR, ACK_RX_NEW)

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    print("patch_knx.py: tunnel acknowledge watch applied to "
          "ip_data_link_layer.cpp")


patch_tunnel_ack()


# --------------------------------------------------------------------------
# Mandatory properties a mask 091A download writes
# --------------------------------------------------------------------------
#
# Product data for KNXnet/IP routers of mask 091A merge a fragment into the
# mask's load procedure that writes PID_COUPL_SERV_CONTROL in the router
# object and PID_ROUTING_BUSY_WAIT_TIME in the KNXnet/IP parameter object.
# The stack has neither for this mask, so the device answers the write with
# zero elements and the download stops.
#
# PID 57: RouterObject creates it only for coupler model 2.0, but 06 Profiles
# A.3.3 lists it for mask 091A as well (read level 3, write level 0). Default
# per 03_05_01 4.5.8: EN_SNA_READ (bit 3) set, everything else off.
#
# PID 78: mandatory for every KNXnet/IP router (03_08_03 2.5.28), default
# 100 ms, range 20..100 ms. Stored only; the routing busy handling of the stack
# keeps its own timing.
#
# Neither may take part in the NVM image. Memory::readMemory() restores the
# interface objects as one byte stream with no per-object length, so a new
# write-enabled DataProperty shifts everything behind it: a device programmed
# by an older firmware then reads element counts out of the neighbouring
# bytes, DataProperty::restore() allocates for them and the boot aborts before
# setup() finishes. Both properties are held in RAM only - nothing evaluates
# them, and the defaults come back after a restart.

VOLATILE_MARKER = "// sbip: DataProperty that stays out of the NVM image"

VOLATILE_CLASS = (
    "\n"
    + VOLATILE_MARKER + "\n"
    "class VolatileDataProperty : public DataProperty\n"
    "{\n"
    "    public:\n"
    "        using DataProperty::DataProperty;\n"
    "        uint8_t* save(uint8_t* buffer) override { return buffer; }\n"
    "        const uint8_t* restore(const uint8_t* buffer) override { return buffer; }\n"
    "        uint16_t saveSize() override { return 0; }\n"
    "};\n"
)

DATAPROP_H = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx", "src", "knx", "data_property.h",
)

COUPL_MARKER = "// sbip: PID_COUPL_SERV_CONTROL for coupler model 1.x (mask 091A)"

COUPL_ANCHOR = (
    "        new DataProperty( PID_SUB_LCGRPCONFIG, true, PDT_BITSET8, 1, "
    "ReadLv3 | WriteLv0, (uint8_t) (LCGRPCONFIG::GROUP_6FFFROUTE | "
    "LCGRPCONFIG::GROUP_7000UNLOCK | LCGRPCONFIG::GROUP_REPEAT)), "
    "// Secondary: data group\n"
)

COUPL_EXTRA = (
    "        " + COUPL_MARKER + "\n"
    "        new VolatileDataProperty( PID_COUPLER_SERVICES_CONTROL, true, PDT_GENERIC_01, 1,"
    " ReadLv3 | WriteLv0, (uint8_t) 0x08),\n"
)

BUSY_MARKER = "// sbip: PID_ROUTING_BUSY_WAIT_TIME, mandatory for KNXnet/IP routers"

BUSY_ANCHOR = (
    "        new DataProperty(PID_TTL, true, PDT_UNSIGNED_CHAR, 1, "
    "ReadLv3 | WriteLv3, (uint8_t)16),\n"
)

BUSY_EXTRA = (
    "        " + BUSY_MARKER + "\n"
    "        new VolatileDataProperty(PID_ROUTING_BUSY_WAIT_TIME, true, PDT_UNSIGNED_INT, 1,"
    " ReadLv3 | WriteLv3, (uint16_t)100),\n"
)


def insert_after(path, marker, anchor, extra, what):
    if not os.path.isfile(path):
        return

    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()

    if marker in source:
        return

    if source.count(anchor) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor for %s not found, a mask 091A download "
            "will stop at this property\n" % what
        )
        return

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(anchor, anchor + extra))

    print("patch_knx.py: %s added to %s" % (what, os.path.basename(path)))


def append_volatile_class():
    if not os.path.isfile(DATAPROP_H):
        return

    with open(DATAPROP_H, "r", encoding="utf-8") as handle:
        source = handle.read()

    if VOLATILE_MARKER in source:
        return

    with open(DATAPROP_H, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source + VOLATILE_CLASS)

    print("patch_knx.py: VolatileDataProperty added to data_property.h")


append_volatile_class()
insert_after(ROUTER, COUPL_MARKER, COUPL_ANCHOR, COUPL_EXTRA, "PID_COUPL_SERV_CONTROL")
insert_after(IPPARAM, BUSY_MARKER, BUSY_ANCHOR, BUSY_EXTRA, "PID_ROUTING_BUSY_WAIT_TIME")


# --------------------------------------------------------------------------
# 13. Show the bus monitor what the coupler does not acknowledge
# --------------------------------------------------------------------------
#
# Symptom: once ETS has programmed the coupler, the bus monitor misses most
# of the line - a line scan shows our requests but hardly any of the traffic
# between the devices, while the same scan unprogrammed shows everything.
#
# Cause: TpUartDataLinkLayer asks isAckRequired() after the seventh byte and
# passes a frame on only when the answer was yes. Bau091A answers yes for a
# group address in the filter table and for an individual address on the
# other side; unprogrammed, sbipRouteUnfiltered makes both say yes to
# everything. The rest is counted as ignored and dropped before it reaches
# frameReceived(), where the hook of patch 6 sits.
#
# Fix: hand those frames to the hook as well, and nothing else - they are
# still neither acknowledged nor routed. The echo of our own frame is left
# out, sendTelegram() has already recorded it as TX. The bus load figure,
# fed from the same hook, now counts the whole line too.

TPRX_C = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx",
    "src",
    "knx",
    "tpuart_data_link_layer.cpp",
)

TPRX_MARKER = "// sbip: bus monitor, frames the coupler does not acknowledge"

TPRX_ANCHOR_DECL = "void TpUartDataLinkLayer::processRxFrame(TpFrame* tpFrame)\n"

TPRX_DECL = (
    TPRX_MARKER + "\n"
    "extern void (*sbipMonitorHook)(uint8_t side, bool outgoing,\n"
    "                               const uint8_t* cemi, uint16_t length);\n"
    "\n"
)

TPRX_ANCHOR = (
    "        if (!(tpFrame->flags() & TP_FRAME_FLAG_ECHO))\n"
    "            rxFrameReceived(tpFrame);\n"
    "    }\n"
)

TPRX_NEW = TPRX_ANCHOR + (
    "    else if (sbipMonitorHook && !(tpFrame->flags() & TP_FRAME_FLAG_ECHO))\n"
    "    {\n"
    "        // sbip: seen on the line, not for us - recorded, not routed.\n"
    "        uint8_t* cemi = tpFrame->cemiData();\n"
    "        sbipMonitorHook(_networkLayerEntity.getEntityIndex(), false,\n"
    "                        cemi, tpFrame->cemiSize());\n"
    "        free(cemi);\n"
    "    }\n"
)


def patch_monitor_unaddressed():
    if not os.path.isfile(TPRX_C):
        return

    with open(TPRX_C, "r", encoding="utf-8") as handle:
        source = handle.read()

    if TPRX_MARKER in source:
        return

    if source.count(TPRX_ANCHOR_DECL) != 1 or source.count(TPRX_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, the bus monitor shows only "
            "what the coupler acknowledges once it is programmed\n"
        )
        return

    source = source.replace(TPRX_ANCHOR_DECL, TPRX_DECL + TPRX_ANCHOR_DECL)
    source = source.replace(TPRX_ANCHOR, TPRX_NEW)

    with open(TPRX_C, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    print("patch_knx.py: unacknowledged TP frames passed to the bus monitor")


if MONITOR_OK:
    patch_monitor_unaddressed()


# --------------------------------------------------------------------------
# 14. One line for the restored configuration instead of a column of numbers
# --------------------------------------------------------------------------
#
# Memory::readMemory() prints a hex dump of the header, then for every saved
# object its offset in the image - with the sign the wrong way round, as
# "flashStart - buffer" - on a line of its own, followed by a line holding a
# single dot. Twenty lines of the boot log that say nothing a reader can use.
#
# Replaced by one line with the size of each part, in the order the stack
# registered them: for mask 091A the device object, the cEMI server object,
# the IP parameters and the facade, then the application program and the
# filter table. The warnings for an image that does not match stay as they
# are. writeMemory() loses its two counting lines for the same reason.

MEMLOG_C = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "knx",
    "src",
    "knx",
    "memory.cpp",
)

MEMLOG_MARKER = "// sbip: restored sizes on one line, see scripts/patch_knx.py"

MEMLOG_EDITS = (
    (
        '    println("readMemory");\n\n',
        "",
    ),
    (
        '    printHex("RESTORED ", flashStart, _metadataSize);\n\n',
        "",
    ),
    (
        '    println("restoring data from flash...");\n'
        '    print("saverestores ");\n'
        "    println(_saveCount);\n"
        "\n"
        "    for (int i = 0; i < _saveCount; i++)\n"
        "    {\n"
        "        println(flashStart - buffer);\n"
        '        println(".");\n'
        "        buffer = _saveRestores[i]->restore(buffer);\n"
        "    }\n"
        "\n"
        '    println("restored saveRestores");\n',
        "    " + MEMLOG_MARKER + "\n"
        '    print("KNX: configuration restored - objects");\n'
        "\n"
        "    for (int i = 0; i < _saveCount; i++)\n"
        "    {\n"
        "        const uint8_t* start = buffer;\n"
        "        buffer = _saveRestores[i]->restore(buffer);\n"
        '        print(i ? "+" : " ");\n'
        "        print((unsigned int)(buffer - start));\n"
        "    }\n"
        "\n"
        '    print(" B");\n',
    ),
    (
        '        println("TableObjects are referring to an older firmware version'
        ' and are not loaded");\n',
        '        println(", tables not loaded:");\n'
        '        println("TableObjects are referring to an older firmware version'
        ' and are not loaded");\n',
    ),
    (
        '    print("tableObjs ");\n'
        "    println(_tableObjCount);\n"
        "\n"
        "    for (int i = 0; i < _tableObjCount; i++)\n"
        "    {\n"
        "        println(flashStart - buffer);\n"
        '        println(".");\n'
        "        buffer = _tableObjects[i]->restore(buffer);\n"
        "        uint16_t memorySize = 0;\n"
        "        buffer = popWord(memorySize, buffer);\n"
        "        println(memorySize);\n",
        '    print(", tables");\n'
        "\n"
        "    for (int i = 0; i < _tableObjCount; i++)\n"
        "    {\n"
        "        buffer = _tableObjects[i]->restore(buffer);\n"
        "        uint16_t memorySize = 0;\n"
        "        buffer = popWord(memorySize, buffer);\n"
        '        print(i ? "+" : " ");\n'
        "        print((unsigned int)memorySize);\n",
    ),
    (
        '    println("restored Tableobjects");\n',
        '    println(" B");\n',
    ),
    (
        '    print("save saveRestores ");\n'
        "    println(_saveCount);\n"
        "\n",
        "",
    ),
    (
        '    print("save tableobjs ");\n'
        "    println(_tableObjCount);\n"
        "\n",
        "",
    ),
)


def patch_memory_log():
    if not os.path.isfile(MEMLOG_C):
        return

    with open(MEMLOG_C, "r", encoding="utf-8") as handle:
        source = handle.read()

    if MEMLOG_MARKER in source:
        return

    for anchor, _ in MEMLOG_EDITS:
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, the boot log keeps "
                "the stack's column of offsets:\n  %s\n"
                % anchor.strip().splitlines()[0]
            )
            return

    for anchor, replacement in MEMLOG_EDITS:
        source = source.replace(anchor, replacement)

    with open(MEMLOG_C, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    print("patch_knx.py: restore log condensed in memory.cpp")


patch_memory_log()


# --------------------------------------------------------------------------
# 15. Answer an extended search in programming mode
# --------------------------------------------------------------------------
#
# ETS locates a KNX IP device in programming mode with a
# SEARCH_REQUEST_EXTENDED carrying the "programming mode" search parameter,
# and only then writes the individual address. platformio.ini switches Core
# v2 on for that. The handler asks the global facade whether programming mode
# is on - and there is no global facade here, KNX_NO_AUTOMATIC_GLOBAL_INSTANCE
# is set because knx_link.cpp builds its own. The device object the layer
# already holds knows the same thing.

SRPPROG_MARKER = "// sbip: no global knx instance, ask the device object"

SRPPROG_ANCHOR = (
    '        println("srpByProgMode");\n'
    "\n"
    "        if (!knx.progMode())\n"
    "            return;\n"
)

SRPPROG_NEW = (
    "        " + SRPPROG_MARKER + "\n"
    "        if (!_deviceObject.progMode())\n"
    "            return;\n"
)


def patch_search_prog_mode():
    with open(TARGET, "r", encoding="utf-8") as handle:
        source = handle.read()

    if SRPPROG_MARKER in source:
        return

    if source.count(SRPPROG_ANCHOR) != 1:
        sys.stderr.write(
            "patch_knx.py: anchor no longer unique, an extended search in "
            "programming mode will not build:\n  %s\n"
            % SRPPROG_ANCHOR.strip().splitlines()[0]
        )
        return

    with open(TARGET, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(SRPPROG_ANCHOR, SRPPROG_NEW))

    print("patch_knx.py: programming mode search parameter fixed in "
          "ip_data_link_layer.cpp")


patch_search_prog_mode()


# --------------------------------------------------------------------------
# 16. Confirm a tunnel client's frame once TP1 has sent it
# --------------------------------------------------------------------------
#
# Symptom: an ETS line scan filled the TP-UART transmit queue within seconds
# - 735 frames in five seconds in the bus monitor, "Ignore frame because
# transmit queue is full!" 138 times - and whatever was dropped there, ETS
# still counted as sent.
#
# Cause: dataRequestFromTunnel() sends the L_Data.con first thing, before
# the frame has even been queued. A tunnel client paces itself by that
# confirmation, so ETS got the go-ahead for the next frame at IP speed while
# TP1 manages some fifty a second. The TP-UART's real confirmation arrived
# later in dataConReceived() and was thrown away, since the frame came from
# a tunnel and not from the local stack.
#
# Fix: a frame that goes onto TP1 is confirmed from dataConReceived(), with
# the outcome the TP-UART reported - negatively when the queue was full,
# which makes ETS repeat it instead of losing it. A frame that stays off the
# bus is confirmed at once as before.
#
# Only the IP layer knows the tunnel addresses (DataLinkLayer::_ipParameters
# stays null, see patch 4), so the TP layer asks the firmware through
# sbipTunnelSourceHook, defined in src/knx_link.cpp. Unset, both places fall
# back to the upstream behaviour.

TUNCON_MARKER = "// sbip: confirmation hook, defined in src/knx_link.cpp"

TUNCON_ANCHOR_DECL = "void DataLinkLayer::dataRequestFromTunnel(CemiFrame& frame)\n"

TUNCON_DECL = (
    TUNCON_MARKER + "\n"
    "extern bool (*sbipTunnelSourceHook)(uint16_t address);\n"
    "\n"
)

TUNCON_ANCHOR_REQ = (
    "void DataLinkLayer::dataRequestFromTunnel(CemiFrame& frame)\n"
    "{\n"
    "    _cemiServer->dataConfirmationToTunnel(frame);\n"
)

TUNCON_NEW_REQ = (
    "void DataLinkLayer::dataRequestFromTunnel(CemiFrame& frame)\n"
    "{\n"
    "    // sbip: decided before local delivery, which may change our address\n"
    "    bool sbipToBus = true;\n"
    "\n"
    "#ifdef KNX_TUNNELING\n"
    "    if (frame.addressType() == AddressType::IndividualAddress &&\n"
    "            (frame.destinationAddress() == _deviceObject.individualAddress() ||\n"
    "             isRoutedPA(frame.destinationAddress()) ||\n"
    "             isTunnelingPA(frame.destinationAddress())))\n"
    "        sbipToBus = false;\n"
    "#endif\n"
    "\n"
    "    // sbip: a frame for TP1 is confirmed by dataConReceived() once the\n"
    "    // TP-UART has sent it - the client paces itself by that.\n"
    "    if (!sbipToBus || sbipTunnelSourceHook == nullptr ||\n"
    "            mediumType() != DptMedium::KNX_TP1 ||\n"
    "            !sbipTunnelSourceHook(frame.sourceAddress()))\n"
    "        _cemiServer->dataConfirmationToTunnel(frame);\n"
)

TUNCON_ANCHOR_OPTI = (
    "    if (frame.addressType() == AddressType::IndividualAddress)\n"
    "    {\n"
    "        if (frame.destinationAddress() == _deviceObject.individualAddress())\n"
    "            return;\n"
    "\n"
    "        if (isRoutedPA(frame.destinationAddress()))\n"
    "            return;\n"
    "\n"
    "        if (isTunnelingPA(frame.destinationAddress()))\n"
    "            return;\n"
    "    }\n"
)

TUNCON_NEW_OPTI = (
    "    // sbip: the same decision as above, taken once\n"
    "    if (!sbipToBus)\n"
    "        return;\n"
)

TUNCON_ANCHOR_CON = (
    "    // if the confirmation was caused by a tunnel request then\n"
    "    // do not send it to the local stack\n"
)

TUNCON_NEW_CON = (
    "    // sbip: the confirmation dataRequestFromTunnel() held back\n"
    "    if (sbipTunnelSourceHook != nullptr &&\n"
    "            mediumType() == DptMedium::KNX_TP1 &&\n"
    "            sbipTunnelSourceHook(source))\n"
    "    {\n"
    "        _cemiServer->dataConfirmationToTunnel(frame);\n"
    "        frame.messageCode(backupMsgCode);\n"
    "        return;\n"
    "    }\n"
    "\n"
) + TUNCON_ANCHOR_CON

TUNCON_EDITS = (
    (TUNCON_ANCHOR_REQ, TUNCON_NEW_REQ),
    (TUNCON_ANCHOR_OPTI, TUNCON_NEW_OPTI),
    (TUNCON_ANCHOR_CON, TUNCON_NEW_CON),
    (TUNCON_ANCHOR_DECL, TUNCON_DECL + TUNCON_ANCHOR_DECL),
)


def patch_tunnel_confirm():
    with open(DLL_C, "r", encoding="utf-8") as handle:
        source = handle.read()

    if TUNCON_MARKER in source:
        return

    for anchor, _ in TUNCON_EDITS:
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, a tunnel client is "
                "confirmed before its frame reaches TP1:\n  %s\n"
                % anchor.strip().splitlines()[0]
            )
            return

    for anchor, replacement in TUNCON_EDITS:
        source = source.replace(anchor, replacement)

    with open(DLL_C, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    print("patch_knx.py: tunnel confirmation deferred to TP1 in "
          "data_link_layer.cpp")


patch_tunnel_confirm()


# --------------------------------------------------------------------------
# 17. Let the firmware decide which path may manage the device
# --------------------------------------------------------------------------
#
# Used as a line coupler into an unprotected line - a garden, a garage - the
# device can be reprogrammed from that line: anyone who knows its address
# opens a connection, rewrites the filter table or LCCONFIG and the inner line
# is open. The programming button does not help, it only guards the address
# assignment.
#
# The device is reached along three paths, told apart here:
#
#     0  KNXnet/IP routing   frames from the multicast, primary interface
#     1  TP1                 frames from the line, secondary interface
#     2  KNXnet/IP tunnel    frames a tunnel client handed over; they enter
#                            through the TP layer, which is where bau091A
#                            put the cEMI server, so srcIfIdx says 1
#
# sbipManagementHook, defined in src/ets_access.cpp, answers per frame.
# Refused are everything addressed to our own individual address, the local
# delivery of broadcasts - address programming, serial number writes - and
# property writes a tunnel client sends as cEMI M_PropWrite. Forwarding to
# the other side is untouched: the lock guards the device, not the line.
#
# A refused T_Connect gets a T_Disconnect back, so the tool reports the
# device unreachable at once instead of running into its timeout.

MGMT_MARKER = "// sbip: management lock, see src/ets_access.cpp"

MGMT_DECL = (
    MGMT_MARKER + "\n"
    "extern bool (*sbipManagementHook)(uint8_t path, uint16_t source, bool individual);\n"
)

# data_link_layer.cpp: mark the frames a tunnel client hands over.
MGMT_TUN_ANCHOR = (
    "    sbipMonitorSuppress = true;\n"
    "    frameReceived(frame);\n"
    "    sbipMonitorSuppress = false;\n"
)

MGMT_TUN_NEW = (
    "    sbipMonitorSuppress = true;\n"
    "    sbipFromTunnel = true;\n"
    "    frameReceived(frame);\n"
    "    sbipFromTunnel = false;\n"
    "    sbipMonitorSuppress = false;\n"
)

MGMT_TUN_ANCHOR_DECL = "void DataLinkLayer::dataRequestFromTunnel(CemiFrame& frame)\n"

MGMT_TUN_DECL = (
    MGMT_MARKER + "\n"
    "// Set while a tunnel client's frame is delivered locally.\n"
    "bool sbipFromTunnel = false;\n"
    "\n"
)

# network_layer_coupler.cpp: the three places that deliver to the local stack.
MGMT_NL_ANCHOR_DECL = (
    "void NetworkLayerCoupler::routeDataIndividual(AckType ack, uint16_t"
    " destination, NPDU& npdu, Priority priority, uint16_t source, uint8_t"
    " srcIfIndex)\n"
)

MGMT_NL_DECL = (
    MGMT_DECL +
    "extern bool sbipFromTunnel;\n"
    "\n"
    "static bool sbipManagementAllowed(uint8_t srcIfIdx, uint16_t source, bool individual)\n"
    "{\n"
    "    // Our own frames, and a build without the firmware side\n"
    "    if (srcIfIdx > 1 || sbipManagementHook == nullptr)\n"
    "        return true;\n"
    "\n"
    "    return sbipManagementHook(sbipFromTunnel ? 2 : srcIfIdx, source, individual);\n"
    "}\n"
    "\n"
)

MGMT_NL_ANCHOR_IND = (
    "        // FORWARD_LOCALLY\n"
    "        //println(\"NetworkLayerCoupler::routeDataIndividual locally\");\n"
)

MGMT_NL_NEW_IND = (
    MGMT_NL_ANCHOR_IND +
    "        if (!sbipManagementAllowed(srcIfIndex, source, true))\n"
    "        {\n"
    "            // sbip: hang up at once rather than let the tool time out\n"
    "            if (npdu.tpdu().type() == Connect)\n"
    "            {\n"
    "                CemiFrame frame(0);\n"
    "                TPDU& tpdu = frame.tpdu();\n"
    "                tpdu.type(Disconnect);\n"
    "                tpdu.sequenceNumber(0);\n"
    "                dataIndividualRequest(AckRequested, source, NetworkLayerParameter,\n"
    "                                      SystemPriority, tpdu);\n"
    "            }\n"
    "            return;\n"
    "        }\n"
    "\n"
)

MGMT_NL_ANCHOR_SYS = (
    "            npdu.frame().systemBroadcast(SysBroadcast);\n"
    "            _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "            return;\n"
)

MGMT_NL_NEW_SYS = (
    "            npdu.frame().systemBroadcast(SysBroadcast);\n"
    "            if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "                _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "            return;\n"
)

MGMT_NL_ANCHOR_BC = (
    "\n"
    "        _transportLayer.dataBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
)

MGMT_NL_NEW_BC = (
    "\n"
    "        if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "            _transportLayer.dataBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
)

MGMT_NL_ANCHOR_SYS2 = (
    "        HopCountType hopType = npdu.hopCount() == 7 ? UnlimitedRouting : NetworkLayerParameter;\n"
    "        _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "    }\n"
)

MGMT_NL_NEW_SYS2 = (
    "        HopCountType hopType = npdu.hopCount() == 7 ? UnlimitedRouting : NetworkLayerParameter;\n"
    "        if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "            _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "    }\n"
)

# cemi_server.cpp: local device management over a tunnel or a configuration
# connection. Reading stays open - ETS reads a few properties before it uses
# the device as a plain interface. The client address writes only change
# what this connection is told, and stay open for the same reason.
MGMT_CEMI_ANCHOR_DECL = "void CemiServer::frameReceived(CemiFrame& frame)\n"

MGMT_CEMI_ANCHOR_WRITE = (
    "    else\n"
    "    {\n"
    "        _bau.propertyValueWrite((ObjectType)objectType, objectInstance,"
    " propertyId, numberOfElements, startIndex, requestData, requestDataSize);\n"
    "    }\n"
)

MGMT_CEMI_NEW_WRITE = (
    "    else if (sbipManagementHook != nullptr && !sbipManagementHook(2, 0, true))\n"
    "    {\n"
    "        // sbip: refused, answered with a negative confirmation below\n"
    "        numberOfElements = 0;\n"
    "    }\n"
) + MGMT_CEMI_ANCHOR_WRITE

MGMT_CEMI_ANCHOR_RESET = (
    "        case M_Reset_req:\n"
    "        {\n"
    "            handleMReset(frame);\n"
)

MGMT_CEMI_NEW_RESET = (
    "        case M_Reset_req:\n"
    "        {\n"
    "            if (sbipManagementHook != nullptr && !sbipManagementHook(2, 0, true))\n"
    "                break;\n"
    "\n"
    "            handleMReset(frame);\n"
)


def knx_source(name):
    return os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx", "src", "knx", name,
    )


def apply_edits(path, edits, what):
    """All edits or none - a lock that covers only some paths is worse than
    no lock, because the dashboard would claim otherwise."""
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()

    if MGMT_MARKER in source:
        return None

    for anchor, _ in edits:
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique, %s:\n  %s\n"
                % (what, anchor.strip().splitlines()[0])
            )
            return False

    for anchor, replacement in edits:
        source = source.replace(anchor, replacement)

    return source


def patch_management_lock():
    files = (
        (DLL_C, (
            (MGMT_TUN_ANCHOR, MGMT_TUN_NEW),
            (MGMT_TUN_ANCHOR_DECL, MGMT_TUN_DECL + MGMT_TUN_ANCHOR_DECL),
        )),
        (knx_source("network_layer_coupler.cpp"), (
            (MGMT_NL_ANCHOR_IND, MGMT_NL_NEW_IND),
            (MGMT_NL_ANCHOR_SYS, MGMT_NL_NEW_SYS),
            (MGMT_NL_ANCHOR_BC, MGMT_NL_NEW_BC),
            (MGMT_NL_ANCHOR_SYS2, MGMT_NL_NEW_SYS2),
            (MGMT_NL_ANCHOR_DECL, MGMT_NL_DECL + MGMT_NL_ANCHOR_DECL),
        )),
        (knx_source("cemi_server.cpp"), (
            (MGMT_CEMI_ANCHOR_WRITE, MGMT_CEMI_NEW_WRITE),
            (MGMT_CEMI_ANCHOR_RESET, MGMT_CEMI_NEW_RESET),
            (MGMT_CEMI_ANCHOR_DECL, MGMT_DECL + "\n" + MGMT_CEMI_ANCHOR_DECL),
        )),
    )

    if not all(os.path.isfile(path) for path, _ in files):
        return

    what = "the ETS access setting has NO effect"
    patched = []

    for path, edits in files:
        source = apply_edits(path, edits, what)
        if source is False:
            return
        if source is not None:
            patched.append((path, source))

    for path, source in patched:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source)

    if patched:
        print("patch_knx.py: management lock applied to %s"
              % ", ".join(os.path.basename(p) for p, _ in patched))


patch_management_lock()


# --------------------------------------------------------------------------
# 18. Announce the core version the device really implements
# --------------------------------------------------------------------------
#
# ETS 6 could program the device over routing but not through its own
# tunnel: "the target computer refused the connection 192.168.179.113:3671",
# and not a single frame in the bus monitor. That is a refused TCP connect.
#
# TCP transport belongs to KNXnet/IP Core version 2, and both search
# responses announce exactly that - they put KNX_SERVICE_FAMILY_CORE into the
# supported service families, which platformio.ini sets to 2 so that the
# stack answers SEARCH_REQUEST_EXTENDED. ETS reads the 2 and opens its tunnel
# over TCP. The stack has no TCP at all: every endpoint it hands out is
# IPV4_UDP, so lwIP answers the connect with a reset.
#
# The description response already says core 1, hard coded. Both search
# responses now say the same. The extended search stays compiled in and
# answered - ETS needs it to find a device in programming mode - it just no
# longer promises a transport the device cannot provide.

CORE_MARKER = "// sbip: core 1 - no TCP here, see patch 18 in scripts/patch_knx.py"

CORE_ANCHOR = "    _supportedServices.serviceVersion(Core, KNX_SERVICE_FAMILY_CORE);\n"

CORE_NEW = (
    "    " + CORE_MARKER + "\n"
    "    _supportedServices.serviceVersion(Core, 1);\n"
)


def patch_core_version():
    base = os.path.join(
        env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
        env["PIOENV"],  # noqa: F821
        "knx", "src", "knx",
    )

    patched = []
    for name in ("knx_ip_search_response.cpp", "knx_ip_search_response_extended.cpp"):
        path = os.path.join(base, name)
        if not os.path.isfile(path):
            continue

        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()

        if CORE_MARKER in source:
            continue

        if source.count(CORE_ANCHOR) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique in %s, the search "
                "response keeps announcing core %s - ETS 6 will try its tunnel "
                "over TCP and be refused\n" % (name, "2")
            )
            continue

        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source.replace(CORE_ANCHOR, CORE_NEW))
        patched.append(name)

    if patched:
        print("patch_knx.py: core version 1 announced in %s" % ", ".join(patched))


patch_core_version()


# ==========================================================================
# KNX Secure, patches 19 - 23. See SECURE.md for the whole picture.
# ==========================================================================
#
# All of them apply only with -DUSE_DATASECURE, which platformio.ini sets.
# Each one is all-or-nothing per file, like patch 17: a security check that
# covers some paths and not others is worse than none, because the dashboard
# would claim otherwise.

def apply_secure_edits(name, marker, edits, what):
    path = knx_source(name)
    if not os.path.isfile(path):
        return False

    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()

    if marker in source:
        return False

    for anchor, _ in edits:
        if source.count(anchor) != 1:
            sys.stderr.write(
                "patch_knx.py: anchor no longer unique in %s, %s:\n  %s\n"
                % (name, what, anchor.strip().splitlines()[0])
            )
            return False

    for anchor, replacement in edits:
        source = source.replace(anchor, replacement)

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source)

    return True


# --------------------------------------------------------------------------
# 19. The KNXnet/IP Secure properties of the IP parameter object
# --------------------------------------------------------------------------
#
# PID 79 tunnelling addresses, 91 backbone key, 92 device authentication
# code, 93 password hashes, 94 secured service families, 95 multicast
# latency tolerance, 96 sync latency fraction, 97 tunnelling users.
#
# They live in the firmware (src/knxip_secure.cpp), not in the property:
# a DataProperty is part of the stack's memory image, and adding one shifts
# every object after it - a device updated to this firmware would read its
# filter table from the wrong offset. Callback properties save nothing, so
# the image of an already programmed device stays valid.
#
# 94 is a function property (PDT_FUNCTION in the KNX property list): command
# [0, service 0, family, on/off], state [0, service 0, family].

SEC19_MARKER = "// sbip: KNXnet/IP Secure properties, see src/knxip_secure.cpp"

SEC19_ANCHOR_INC = '#include "callback_property.h"\n'

SEC19_INC = (
    '#include "callback_property.h"\n'
    '#include "function_property.h"\n'
    "\n"
    + SEC19_MARKER + "\n"
    "extern uint8_t (*sbipIpSecureRead)(uint8_t pid, uint16_t start, uint8_t count, uint8_t* data);\n"
    "extern uint8_t (*sbipIpSecureWrite)(uint8_t pid, uint16_t start, uint8_t count, const uint8_t* data);\n"
    "extern void (*sbipIpSecureFunction)(bool command, uint8_t pid, uint8_t* data, uint8_t length,\n"
    "                                    uint8_t* result, uint8_t& resultLength);\n"
)

SEC19_ANCHOR_PROPS = (
    "        new DataProperty(PID_FRIENDLY_NAME, true, PDT_UNSIGNED_CHAR, 30, ReadLv3 | WriteLv3)\n"
    "    };\n"
)


def sec19_property(pid, pdt, count):
    return (
        "        new CallbackProperty<IpParameterObject>(this, (PropertyID)%d, true, %s, %s, ReadLv3 | WriteLv3,\n"
        "            [](IpParameterObject*, uint16_t start, uint8_t count, uint8_t* data) -> uint8_t\n"
        "            { return sbipIpSecureRead ? sbipIpSecureRead(%d, start, count, data) : 0; },\n"
        "            [](IpParameterObject*, uint16_t start, uint8_t count, const uint8_t* data) -> uint8_t\n"
        "            { return sbipIpSecureWrite ? sbipIpSecureWrite(%d, start, count, data) : 0; }),\n"
        % (pid, pdt, count, pid, pid)
    )


SEC19_PROPS = (
    "        new DataProperty(PID_FRIENDLY_NAME, true, PDT_UNSIGNED_CHAR, 30, ReadLv3 | WriteLv3),\n"
    "        " + SEC19_MARKER + "\n"
    + sec19_property(79, "PDT_UNSIGNED_CHAR", "KNX_TUNNELING")
    + sec19_property(91, "PDT_GENERIC_16", "1")
    + sec19_property(92, "PDT_GENERIC_16", "1")
    + sec19_property(93, "PDT_GENERIC_16", "(KNX_TUNNELING + 1)")
    + "        new FunctionProperty<IpParameterObject>(this, (PropertyID)94,\n"
    "            [](IpParameterObject*, uint8_t* data, uint8_t length, uint8_t* result, uint8_t& resultLength) -> void\n"
    "            { if (sbipIpSecureFunction) sbipIpSecureFunction(true, 94, data, length, result, resultLength); else resultLength = 0; },\n"
    "            [](IpParameterObject*, uint8_t* data, uint8_t length, uint8_t* result, uint8_t& resultLength) -> void\n"
    "            { if (sbipIpSecureFunction) sbipIpSecureFunction(false, 94, data, length, result, resultLength); else resultLength = 0; }),\n"
    + sec19_property(95, "PDT_UNSIGNED_INT", "1")
    + sec19_property(96, "PDT_SCALING", "1")
    + sec19_property(97, "PDT_GENERIC_02", "(2 * KNX_TUNNELING)").rstrip(",\n") + "\n"
    "    };\n"
)


def patch_ipsecure_properties():
    if apply_secure_edits(
        "ip_parameter_object.cpp", SEC19_MARKER,
        ((SEC19_ANCHOR_INC, SEC19_INC), (SEC19_ANCHOR_PROPS, SEC19_PROPS)),
        "the KNXnet/IP Secure properties are MISSING - ETS cannot write the keys",
    ):
        print("patch_knx.py: KNXnet/IP Secure properties added to ip_parameter_object.cpp")


patch_ipsecure_properties()


# --------------------------------------------------------------------------
# 20. Offer a connecting secure user only the tunnels assigned to it
# --------------------------------------------------------------------------
#
# The stack hands the first free tunnel to whoever connects. With secure
# tunnelling a user may only use the addresses PID 97 assigns to it; the
# firmware knows which user sent the CONNECT_REQUEST and answers per slot.

SEC20_MARKER = "// sbip: tunnel slots per secure user, see src/knxip_shim.cpp"

SEC20_ANCHOR_DECL = (
    "void IpDataLinkLayer::loopHandleConnectRequest(uint8_t* buffer, uint16_t length,"
    " uint32_t& src_addr, uint16_t& src_port)\n"
)

SEC20_DECL = (
    SEC20_MARKER + "\n"
    "extern bool (*sbipTunnelSlotHook)(uint8_t slot);\n"
    "\n"
    + SEC20_ANCHOR_DECL
)

SEC20_ANCHOR_FREE = (
    "            if (tunnels[i].ChannelId == 0 && firstFreeTunnel < 0)\n"
    "                firstFreeTunnel = i;\n"
)

SEC20_FREE = (
    "            if (tunnels[i].ChannelId == 0 && firstFreeTunnel < 0 &&\n"
    "                    (sbipTunnelSlotHook == nullptr || sbipTunnelSlotHook(i)))\n"
    "                firstFreeTunnel = i;\n"
)


def patch_tunnel_slots():
    if apply_secure_edits(
        "ip_data_link_layer.cpp", SEC20_MARKER,
        ((SEC20_ANCHOR_DECL, SEC20_DECL), (SEC20_ANCHOR_FREE, SEC20_FREE)),
        "secure users get ANY free tunnel",
    ):
        print("patch_knx.py: tunnel slot hook applied to ip_data_link_layer.cpp")


patch_tunnel_slots()


# --------------------------------------------------------------------------
# 21. Keep the security object out of the memory image, give it a real FDSK
# --------------------------------------------------------------------------
#
# The coupler BAU registers its security object with the memory image right
# after the device object. Switching USE_DATASECURE on would therefore move
# every object behind it, and a device updated from a firmware without it
# would restore its filter table from the wrong place. The firmware keeps the
# object in NVS instead (src/knx_link.cpp).
#
# configured() demanded a loaded security object as well. A device ETS
# programs without security never loads it, so it would count as
# unprogrammed forever - and the firmware then forwards every group telegram
# unfiltered. Only a device in secure mode needs it.
#
# The FDSK was a constant, 00 01 02 .. 0F, on every device built with this
# stack. The factory reset now restores the device's own one, and for the
# erase codes that keep the address too.

SEC21_MARKER = "// sbip: security object kept by the firmware, see scripts/patch_knx.py 21"

SEC21_COUPLER_ANCHOR = (
    "    _memory.addSaveRestore(&_deviceObj);\n"
    "#ifdef USE_DATASECURE\n"
    "    _memory.addSaveRestore(&_secIfObj);\n"
    "#endif\n"
)

SEC21_COUPLER_NEW = (
    "    _memory.addSaveRestore(&_deviceObj);\n"
    "    " + SEC21_MARKER + "\n"
)

SEC21_CONF_ANCHOR = (
    "    _configured = _routerObj.loadState() == LS_LOADED;\n"
    "#ifdef USE_DATASECURE\n"
    "    _configured &= _secIfObj.loadState() == LS_LOADED;\n"
    "#endif\n"
)

SEC21_CONF_NEW = (
    "    _configured = _routerObj.loadState() == LS_LOADED;\n"
    "#ifdef USE_DATASECURE\n"
    "    " + SEC21_MARKER + "\n"
    "    // Only a device in secure mode was given a security object to load.\n"
    "    _configured &= _secIfObj.loadState() == LS_LOADED || !_secIfObj.isSecurityModeEnabled();\n"
    "#endif\n"
)

SEC21_SIO_ANCHOR_DECL = "SecurityInterfaceObject::SecurityInterfaceObject()\n"

SEC21_SIO_DECL = (
    SEC21_MARKER + "\n"
    "extern const uint8_t* (*sbipFdskHook)();\n"
    "\n"
    + SEC21_SIO_ANCHOR_DECL
)

SEC21_SIO_ANCHOR_RESET = (
    "    if (eraseCode == FactoryReset)\n"
    "    {\n"
    "        // TODO handle different erase codes\n"
    "        println(\"Factory reset of security interface object requested.\");\n"
    "        setSecurityMode(false);\n"
    "        property(PID_TOOL_KEY)->write(1, 1, _fdsk);\n"
    "    }\n"
)

SEC21_SIO_RESET = (
    "    if (eraseCode == FactoryReset || eraseCode == FactoryResetWithoutIA)\n"
    "    {\n"
    "        println(\"Factory reset of security interface object requested.\");\n"
    "        setSecurityMode(false);\n"
    "        loadState(LS_UNLOADED);\n"
    "        property(PID_TOOL_KEY)->write(1, 1, sbipFdskHook ? sbipFdskHook() : _fdsk);\n"
    "    }\n"
)


def patch_security_object():
    done = []

    if apply_secure_edits(
        "bau_systemB_coupler.cpp", SEC21_MARKER,
        ((SEC21_COUPLER_ANCHOR, SEC21_COUPLER_NEW),),
        "the memory image of programmed devices would be SHIFTED",
    ):
        done.append("bau_systemB_coupler.cpp")

    if apply_secure_edits(
        "bau091A.cpp", SEC21_MARKER,
        ((SEC21_CONF_ANCHOR, SEC21_CONF_NEW),),
        "a device without secure mode never counts as programmed",
    ):
        done.append("bau091A.cpp")

    if apply_secure_edits(
        "security_interface_object.cpp", SEC21_MARKER,
        ((SEC21_SIO_ANCHOR_DECL, SEC21_SIO_DECL),
         (SEC21_SIO_ANCHOR_RESET, SEC21_SIO_RESET)),
        "the factory reset restores the stack's constant FDSK",
    ):
        done.append("security_interface_object.cpp")

    if done:
        print("patch_knx.py: security object patched in %s" % ", ".join(done))


patch_security_object()


# --------------------------------------------------------------------------
# 22. Secure application layer: randomness, sequence numbers, auth-only MAC,
#     no plain text in the log
# --------------------------------------------------------------------------
#
# getRandomNumber() returned 0x000102030405. It is the challenge of every
# S-A_Sync_Req and the mask of every S-A_Sync_Res.
#
# The sending sequence numbers lived in RAM only and started over after a
# restart: 50 under the tool key. The ETS had long accepted higher ones and
# discards everything the device sends. They now come from and go to the
# firmware's high-water marks, and a value ETS writes into
# PID_SEQUENCE_NUMBER_SENDING (secure commissioning does exactly that) is
# honoured instead of ignored. The last number accepted from the tool is
# kept as well - without it a recorded frame could be replayed after a
# restart.
#
# The authentication-only MAC had three faults against AN158: the SCF was
# missing from the additional data, B0 announced the APDU as payload, and
# the first cipher block was taken instead of the last. The decrypt side
# also overwrote the received APDU with the SCF and sequence number. ETS uses
# authentication + confidentiality for tool access, so management was never
# affected, but group telegrams with authentication only were.
#
# The file prints every frame it handles, and the plain text of every frame
# it decrypts. With the log in the dashboard that included the tool key ETS
# writes during commissioning. Its prints are compiled out.

SEC22_MARKER = "// sbip: secure application layer, see scripts/patch_knx.py 22"

SEC22_ANCHOR_INC = '#include "aes.hpp"\n'

SEC22_INC = (
    '#include "aes.hpp"\n'
    "\n"
    + SEC22_MARKER + "\n"
    "extern void (*sbipRandomHook)(uint8_t* out, size_t length);\n"
    "extern uint64_t (*sbipSequenceHook)(uint8_t counter, uint64_t value, bool store);\n"
    "\n"
    "// Every print of this file is a trace of frames and of their plain text.\n"
    "#define print(...) do {} while (0)\n"
    "#define println(...) do {} while (0)\n"
    "#define printHex(...) do {} while (0)\n"
    "#define printPDU() length()\n"
)

SEC22_ANCHOR_RANDOM = (
    "    return 0x000102030405; // TODO: generate random number\n"
)

SEC22_RANDOM = (
    "    uint8_t random[6] = {0};\n"
    "\n"
    "    if (sbipRandomHook)\n"
    "        sbipRandomHook(random, sizeof(random));\n"
    "\n"
    "    return sixBytesToUInt64(random);\n"
)

SEC22_ANCHOR_NEXT = (
    "uint64_t SecureApplicationLayer::nextSequenceNumber(bool toolAccess)\n"
    "{\n"
    "    return toolAccess ? _sequenceNumberToolAccess : _sequenceNumber;\n"
    "}\n"
)

SEC22_NEXT = (
    "uint64_t SecureApplicationLayer::nextSequenceNumber(bool toolAccess)\n"
    "{\n"
    "    // One counter, as AN158 has it: PID_SEQUENCE_NUMBER_SENDING. The stack\n"
    "    // keeps a second one for tool access (PID 250, not in the standard);\n"
    "    // both continue from the highest of everything known - the two members,\n"
    "    // what ETS wrote into either property, and the firmware's high-water\n"
    "    // mark from before the restart.\n"
    "    uint64_t next = _sequenceNumber > _sequenceNumberToolAccess ? _sequenceNumber : _sequenceNumberToolAccess;\n"
    "    const PropertyID pids[2] = {PID_SEQUENCE_NUMBER_SENDING, PID_TOOL_SEQUENCE_NUMBER_SENDING};\n"
    "\n"
    "    for (PropertyID pid : pids)\n"
    "    {\n"
    "        uint8_t written[6] = {0};\n"
    "\n"
    "        if (_secIfObj.property(pid)->read(1, 1, written) == 1 && sixBytesToUInt64(written) > next)\n"
    "            next = sixBytesToUInt64(written);\n"
    "    }\n"
    "\n"
    "    if (sbipSequenceHook)\n"
    "    {\n"
    "        uint64_t floor = sbipSequenceHook(0, next, false);\n"
    "\n"
    "        if (floor > next)\n"
    "            next = floor;\n"
    "    }\n"
    "\n"
    "    if (next == 0)\n"
    "        next = 1;\n"
    "\n"
    "    (toolAccess ? _sequenceNumberToolAccess : _sequenceNumber) = next;\n"
    "    return next;\n"
    "}\n"
)

SEC22_ANCHOR_UPDATE = (
    "    // Also update the properties accordingly\n"
    "    _secIfObj.setSequenceNumber(toolAccess, seqNum);\n"
)

SEC22_UPDATE = (
    "    // Also update the properties accordingly\n"
    "    _secIfObj.setSequenceNumber(toolAccess, seqNum);\n"
    "\n"
    "    if (sbipSequenceHook)\n"
    "        sbipSequenceHook(0, seqNum, true);\n"
)

SEC22_ANCHOR_LASTVALID = (
    "        if (srcAddr == _deviceObj.individualAddress())\n"
    "            return _sequenceNumberToolAccess;\n"
    "\n"
    "        return _lastValidSequenceNumberTool;\n"
)

SEC22_LASTVALID = (
    "        if (srcAddr == _deviceObj.individualAddress())\n"
    "            return _sequenceNumberToolAccess;\n"
    "\n"
    "        if (sbipSequenceHook)\n"
    "        {\n"
    "            uint64_t stored = sbipSequenceHook(1, _lastValidSequenceNumberTool, false);\n"
    "\n"
    "            if (stored > _lastValidSequenceNumberTool)\n"
    "                _lastValidSequenceNumberTool = stored;\n"
    "        }\n"
    "\n"
    "        return _lastValidSequenceNumberTool;\n"
)

SEC22_ANCHOR_UPDVALID = (
    "        // TODO: check if we really have to support multiple tools at the same time\n"
    "        _lastValidSequenceNumberTool = seqNo;\n"
)

SEC22_UPDVALID = (
    "    {\n"
    "        // TODO: check if we really have to support multiple tools at the same time\n"
    "        _lastValidSequenceNumberTool = seqNo;\n"
    "\n"
    "        if (sbipSequenceHook)\n"
    "            sbipSequenceHook(1, seqNo, true);\n"
    "    }\n"
)

SEC22_ANCHOR_AUTHDEF = (
    "uint32_t SecureApplicationLayer::calcAuthOnlyMac(uint8_t* apdu, uint8_t apduLength,"
    " const uint8_t* key, uint8_t* iv, uint8_t* ctr0)\n"
    "{\n"
    "    uint16_t bufLen = 2 + apduLength; // 2 bytes for the length field (uint16_t)\n"
    "    // AES-128 operates on blocks of 16 bytes, add padding\n"
    "    uint16_t bufLenPadded = (bufLen + 15) / 16 * 16;\n"
    "    uint8_t buffer[bufLenPadded];\n"
    "    // Make sure to have zeroes everywhere, because of the padding\n"
    "    memset(buffer, 0x00, bufLenPadded);\n"
    "\n"
    "    uint8_t* pBuf = buffer;\n"
    "\n"
    "    pBuf = pushWord(apduLength, pBuf);\n"
    "    pBuf = pushByteArray(apdu, apduLength, pBuf);\n"
    "\n"
    "    encryptAesCbc(buffer, bufLenPadded, iv, key);\n"
    "    xcryptAesCtr(buffer, 4, ctr0, key); // 4 bytes only for the MAC\n"
    "\n"
    "    uint32_t mac;\n"
    "    popInt(mac, &buffer[0]);\n"
    "\n"
    "    return mac;\n"
    "}\n"
)

SEC22_AUTHDEF = (
    "uint32_t SecureApplicationLayer::calcAuthOnlyMac(uint8_t* apdu, uint8_t apduLength,"
    " const uint8_t* key, uint8_t* iv, uint8_t* ctr0, uint8_t scf)\n"
    "{\n"
    "    // AN158: the additional data are SCF and APDU, B0 announces no payload,\n"
    "    // and the MAC is the last cipher block.\n"
    "    iv[15] = 0x00;\n"
    "\n"
    "    uint16_t adLength = 1 + apduLength;\n"
    "    uint16_t bufLen = 2 + adLength;\n"
    "    uint16_t bufLenPadded = (bufLen + 15) / 16 * 16;\n"
    "    uint8_t buffer[bufLenPadded];\n"
    "    memset(buffer, 0x00, bufLenPadded);\n"
    "\n"
    "    uint8_t* pBuf = buffer;\n"
    "    pBuf = pushWord(adLength, pBuf);\n"
    "    pBuf = pushByte(scf, pBuf);\n"
    "    pBuf = pushByteArray(apdu, apduLength, pBuf);\n"
    "\n"
    "    encryptAesCbc(buffer, bufLenPadded, iv, key);\n"
    "\n"
    "    uint8_t macBytes[4];\n"
    "    memcpy(macBytes, &buffer[bufLenPadded - 16], 4);\n"
    "    xcryptAesCtr(macBytes, 4, ctr0, key);\n"
    "\n"
    "    uint32_t mac;\n"
    "    popInt(mac, macBytes);\n"
    "\n"
    "    return mac;\n"
    "}\n"
)

SEC22_ANCHOR_AUTHDEC = (
    "        uint32_t calculatedMac = calcAuthOnlyMac(plainApdu, remainingPlainApduLength, key, iv, ctr0);\n"
)

SEC22_AUTHDEC = (
    "        uint32_t calculatedMac = calcAuthOnlyMac(plainApdu, remainingPlainApduLength, key, iv, ctr0, scf);\n"
)

SEC22_ANCHOR_AUTHCOPY = (
    "        memcpy(plainApdu, secureAsdu, remainingPlainApduLength);\n"
)

SEC22_AUTHCOPY = (
    "        // sbip: plainApdu already holds the APDU; secureAsdu points at the SCF.\n"
)

SEC22_ANCHOR_AUTHENC = (
    "        uint32_t tmpMac = calcAuthOnlyMac(apdu, apduLength, key, iv, ctr0);\n"
)

SEC22_AUTHENC = (
    "        uint32_t tmpMac = calcAuthOnlyMac(apdu, apduLength, key, iv, ctr0, scf);\n"
)

SEC22_H_ANCHOR = (
    "        uint32_t calcAuthOnlyMac(uint8_t* apdu, uint8_t apduLength, const uint8_t* key,"
    " uint8_t* iv, uint8_t* ctr0);\n"
)

SEC22_H_NEW = (
    "        " + SEC22_MARKER + "\n"
    "        uint32_t calcAuthOnlyMac(uint8_t* apdu, uint8_t apduLength, const uint8_t* key,"
    " uint8_t* iv, uint8_t* ctr0, uint8_t scf);\n"
)


def patch_secure_application_layer():
    done = []

    if apply_secure_edits(
        "secure_application_layer.h", SEC22_MARKER,
        ((SEC22_H_ANCHOR, SEC22_H_NEW),),
        "the authentication-only MAC stays wrong",
    ):
        done.append("secure_application_layer.h")

    if apply_secure_edits(
        "secure_application_layer.cpp", SEC22_MARKER,
        ((SEC22_ANCHOR_INC, SEC22_INC),
         (SEC22_ANCHOR_RANDOM, SEC22_RANDOM),
         (SEC22_ANCHOR_NEXT, SEC22_NEXT),
         (SEC22_ANCHOR_UPDATE, SEC22_UPDATE),
         (SEC22_ANCHOR_LASTVALID, SEC22_LASTVALID),
         (SEC22_ANCHOR_UPDVALID, SEC22_UPDVALID),
         (SEC22_ANCHOR_AUTHDEF, SEC22_AUTHDEF),
         (SEC22_ANCHOR_AUTHDEC, SEC22_AUTHDEC),
         (SEC22_ANCHOR_AUTHCOPY, SEC22_AUTHCOPY),
         (SEC22_ANCHOR_AUTHENC, SEC22_AUTHENC)),
        "Data Secure uses a CONSTANT challenge and forgets its sequence numbers",
    ):
        done.append("secure_application_layer.cpp")

    if done:
        print("patch_knx.py: secure application layer patched in %s" % ", ".join(done))


patch_secure_application_layer()


# --------------------------------------------------------------------------
# 23. Access policies for management services
# --------------------------------------------------------------------------
#
# The stack decrypts S-A_Data and passes the security it found on, but
# nothing ever looks at it: in secure mode a plain A_PropertyValue_Write is
# executed like a secured one, and the key properties can be read by anyone.
# 3/5/1 assigns every service and property an access policy by role (tool,
# runtime key, none) and security (none, auth, auth+conf), separately for
# secure mode on and off. src/knx_access_policy.cpp holds the table and
# decides; here it is asked at the three places the application layer hands
# incoming services to the BAU, and by the cEMI server for local management.
#
# A refused property service is answered the way the specification asks for
# an inaccessible property - no elements, or AccessDenied - so ETS reports
# the refusal instead of running into a timeout. Everything else is dropped.

SEC23_MARKER = "// sbip: access policies, see src/knx_access_policy.cpp"

SEC23_AL_ANCHOR_DECL = "void ApplicationLayer::transportLayer(TransportLayer& layer)\n"

SEC23_AL_DECL = (
    SEC23_MARKER + "\n"
    "// 0 allowed, 1 denied, 2 A_DeviceDescriptor_Read to be answered with FFFFh\n"
    "extern uint8_t (*sbipAccessHook)(uint16_t apduType, const uint8_t* data, uint16_t length,\n"
    "                                 bool toolAccess, uint8_t dataSecurity);\n"
    "\n"
    "static uint8_t sbipAccessCheck(APDU& apdu, const SecurityControl& secCtrl)\n"
    "{\n"
    "    if (sbipAccessHook == nullptr)\n"
    "        return 0;\n"
    "\n"
    "    return sbipAccessHook(apdu.type(), apdu.data(), apdu.length(), secCtrl.toolAccess,\n"
    "                          (uint8_t)secCtrl.dataSecurity);\n"
    "}\n"
    "\n"
    "// A refused service answered the way AN193 and 3/3/7 ask for an\n"
    "// inaccessible resource. Anything not listed is dropped.\n"
    "static void sbipAccessDenied(ApplicationLayer& al, HopCountType hopType, Priority priority,\n"
    "                             uint16_t tsap, APDU& apdu, const SecurityControl& secCtrl, uint8_t verdict)\n"
    "{\n"
    "    const uint8_t* data = apdu.data();\n"
    "    uint8_t denied = ReturnCodes::AccessDenied;\n"
    "\n"
    "    switch (apdu.type())\n"
    "    {\n"
    "        case DeviceDescriptorRead:\n"
    "        {\n"
    "            // AN193 2.2.4.5: type 0 as FFFFh, any other type as 3Fh.\n"
    "            uint8_t descriptorType = data[0] & 0x3f;\n"
    "            uint8_t voidDescriptor[2] = {0xff, 0xff};\n"
    "\n"
    "            if (verdict == 2)\n"
    "                al.deviceDescriptorReadResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
    "                                                descriptorType == 0 ? 0 : 0x3f, voidDescriptor);\n"
    "            break;\n"
    "        }\n"
    "\n"
    "        case PropertyValueRead:\n"
    "        case PropertyValueWrite:\n"
    "        {\n"
    "            uint16_t startIndex = ((data[3] & 0x0f) << 8) | data[4];\n"
    "            al.propertyValueReadResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
    "                                         data[1], data[2], 0, startIndex, nullptr, 0);\n"
    "            break;\n"
    "        }\n"
    "\n"
    "        case PropertyDescriptionRead:\n"
    "            // AN193 2.2.1: write_enable, type, max_nr_of_elem and access zero.\n"
    "            al.propertyDescriptionReadResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
    "                                               data[1], data[2], data[3], false, 0, 0, 0);\n"
    "            break;\n"
    "\n"
    "        case PropertyExtDescriptionRead:\n"
    "        {\n"
    "            uint16_t objectType = (data[1] << 8) | data[2];\n"
    "            uint16_t objectInstance = (data[3] << 4) | (data[4] >> 4);\n"
    "            uint16_t propertyId = ((data[4] & 0x0f) << 8) | data[5];\n"
    "            uint8_t descriptionType = (data[6] & 0xf0) >> 4;\n"
    "            uint16_t propertyIndex = ((data[7] & 0x0f) << 8) | data[8];\n"
    "            al.propertyExtDescriptionReadResponse(AckRequested, priority, hopType, tsap, secCtrl, objectType,\n"
    "                                                  objectInstance, propertyId, propertyIndex, descriptionType,\n"
    "                                                  false, 0, 0, 0);\n"
    "            break;\n"
    "        }\n"
    "\n"
    "        case PropertyValueExtRead:\n"
    "        case PropertyValueExtWriteCon:\n"
    "        {\n"
    "            uint16_t objectType = (data[1] << 8) | data[2];\n"
    "            uint8_t objectInstance = (data[3] << 4) | (data[4] >> 4);\n"
    "            uint16_t propertyId = ((data[4] & 0x0f) << 8) | data[5];\n"
    "            uint16_t startIndex = ((data[7] & 0x0f) << 8) | data[8];\n"
    "\n"
    "            if (apdu.type() == PropertyValueExtRead)\n"
    "                al.propertyValueExtReadResponse(AckRequested, priority, hopType, tsap, secCtrl, objectType,\n"
    "                                                objectInstance, propertyId, 0, startIndex, nullptr, 0);\n"
    "            else\n"
    "                al.propertyValueExtWriteConResponse(AckRequested, priority, hopType, tsap, secCtrl, objectType,\n"
    "                                                    objectInstance, propertyId, data[6], startIndex, denied);\n"
    "            break;\n"
    "        }\n"
    "\n"
    "        case FunctionPropertyCommand:\n"
    "        case FunctionPropertyState:\n"
    "            al.functionPropertyStateResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
    "                                             data[1], data[2], &denied, 1);\n"
    "            break;\n"
    "\n"
    "        case FunctionPropertyExtCommand:\n"
    "        case FunctionPropertyExtState:\n"
    "        {\n"
    "            uint16_t objectType = (data[1] << 8) | data[2];\n"
    "            uint8_t objectInstance = (data[3] << 4) | (data[4] >> 4);\n"
    "            uint16_t propertyId = ((data[4] & 0x0f) << 8) | data[5];\n"
    "            al.functionPropertyExtStateResponse(AckRequested, priority, hopType, tsap, secCtrl, objectType,\n"
    "                                                objectInstance, propertyId, &denied, 1);\n"
    "            break;\n"
    "        }\n"
    "\n"
    "        default:\n"
    "            break;\n"
    "    }\n"
    "}\n"
    "\n"
    + SEC23_AL_ANCHOR_DECL
)

SEC23_AL_ANCHOR_IND = (
    "void ApplicationLayer::individualIndication(HopCountType hopType, Priority priority,"
    " uint16_t tsap, APDU& apdu, const SecurityControl& secCtrl)\n"
    "{\n"
    "    uint8_t* data = apdu.data();\n"
)

SEC23_AL_IND = (
    SEC23_AL_ANCHOR_IND
    + "\n"
    "    uint8_t sbipVerdict = sbipAccessCheck(apdu, secCtrl);\n"
    "\n"
    "    if (sbipVerdict != 0)\n"
    "    {\n"
    "        sbipAccessDenied(*this, hopType, priority, tsap, apdu, secCtrl, sbipVerdict);\n"
    "        return;\n"
    "    }\n"
)

SEC23_AL_ANCHOR_BC = (
    "void ApplicationLayer::dataBroadcastIndication(HopCountType hopType, Priority priority,"
    " uint16_t source, APDU& apdu, const SecurityControl& secCtrl)\n"
    "{\n"
    "    uint8_t* data = apdu.data();\n"
)

SEC23_AL_BC = (
    SEC23_AL_ANCHOR_BC
    + "\n"
    "    if (sbipAccessCheck(apdu, secCtrl) != 0)\n"
    "        return;\n"
)

SEC23_AL_ANCHOR_SBC = (
    "void ApplicationLayer::dataSystemBroadcastIndication(HopCountType hopType, Priority priority,"
    " uint16_t source, APDU& apdu, const SecurityControl& secCtrl)\n"
    "{\n"
    "    const uint8_t* data = apdu.data();\n"
)

SEC23_AL_SBC = (
    SEC23_AL_ANCHOR_SBC
    + "\n"
    "    if (sbipAccessCheck(apdu, secCtrl) != 0)\n"
    "        return;\n"
)

SEC23_CEMI_ANCHOR_DECL = "void CemiServer::frameReceived(CemiFrame& frame)\n"

SEC23_CEMI_DECL = (
    SEC23_MARKER + "\n"
    "extern bool (*sbipCemiAccessHook)(uint16_t objectType, uint8_t propertyId, bool write);\n"
    "\n"
    + SEC23_CEMI_ANCHOR_DECL
)

SEC23_CEMI_ANCHOR_SWITCH = (
    "{\n"
    "    switch (frame.messageCode())\n"
    "    {\n"
    "        case L_data_req:\n"
    "        {\n"
    "            handleLData(frame);\n"
)

SEC23_CEMI_SWITCH = (
    "{\n"
    "    // A refused property access gets no elements: the handlers answer\n"
    "    // that with a negative confirmation.\n"
    "    if ((frame.messageCode() == M_PropRead_req || frame.messageCode() == M_PropWrite_req) &&\n"
    "            sbipCemiAccessHook != nullptr)\n"
    "    {\n"
    "        uint16_t objectType = (frame.data()[1] << 8) | frame.data()[2];\n"
    "\n"
    "        if (!sbipCemiAccessHook(objectType, frame.data()[4], frame.messageCode() == M_PropWrite_req))\n"
    "            frame.data()[5] &= 0x0F;\n"
    "    }\n"
    "\n"
    "    switch (frame.messageCode())\n"
    "    {\n"
    "        case L_data_req:\n"
    "        {\n"
    "            handleLData(frame);\n"
)


def patch_access_policies():
    done = []

    if apply_secure_edits(
        "application_layer.cpp", SEC23_MARKER,
        ((SEC23_AL_ANCHOR_DECL, SEC23_AL_DECL),
         (SEC23_AL_ANCHOR_IND, SEC23_AL_IND),
         (SEC23_AL_ANCHOR_BC, SEC23_AL_BC),
         (SEC23_AL_ANCHOR_SBC, SEC23_AL_SBC)),
        "management is NOT checked against the access policies",
    ):
        done.append("application_layer.cpp")

    if apply_secure_edits(
        "cemi_server.cpp", SEC23_MARKER,
        ((SEC23_CEMI_ANCHOR_DECL, SEC23_CEMI_DECL),
         (SEC23_CEMI_ANCHOR_SWITCH, SEC23_CEMI_SWITCH)),
        "local cEMI management is NOT checked against the access policies",
    ):
        done.append("cemi_server.cpp")

    if done:
        print("patch_knx.py: access policies applied to %s" % ", ".join(done))


patch_access_policies()


# --------------------------------------------------------------------------
# 24. Announce the KNXnet/IP capabilities the device has
# --------------------------------------------------------------------------
#
# PID_KNXNETIP_DEVICE_CAPABILITIES (3/8/3, 2.5.19) is a bit set of the
# supported service families: 0 device management, 1 tunnelling, 2 routing,
# 6 security. The stack answers 0001h, device management alone, although it
# tunnels and routes. 03_08_09 2.6.2.1 asks for the security bit as well.

SEC24_MARKER = "// sbip: device management, tunnelling, routing, security (3/8/3 2.5.19)"

SEC24_ANCHOR = "            pushWord(0x1, data);\n"

SEC24_NEW = (
    "            " + SEC24_MARKER + "\n"
    "            pushWord(0x0047, data);\n"
)


def patch_device_capabilities():
    if apply_secure_edits(
        "ip_parameter_object.cpp", SEC24_MARKER,
        ((SEC24_ANCHOR, SEC24_NEW),),
        "PID_KNXNETIP_DEVICE_CAPABILITIES keeps claiming device management only",
    ):
        print("patch_knx.py: KNXnet/IP device capabilities corrected in ip_parameter_object.cpp")


patch_device_capabilities()


# --------------------------------------------------------------------------
# 25. No frame longer than the TP-UART can send
# --------------------------------------------------------------------------
#
# A KNX Data Secure frame carries 13 octets of overhead, so almost every
# secured management frame is an extended one. The TP-UART 2 emulator on the
# SB-Interface sends extended frames of up to 64 octets since version 0.10
# and says so in its answer to U_EmuIdentify; an older one, or a genuine
# TP-UART the firmware knows nothing about, gets standard frames only.
# src/knx_link.cpp keeps that limit in sbipTpMaxFrame. A longer frame handed
# to the TP-UART is lost or garbled on the line; refused here, the sender
# gets a negative L_Data.con and knows. The router object announces the same
# limit in PID_MAX_APDULENGTH_ROUTING, so ETS does not try in the first place.

SEC25_MARKER = "// sbip: no frame longer than the TP-UART can send"

SEC25_ANCHOR_DECL = "bool TpUartDataLinkLayer::sendFrame(CemiFrame& cemiFrame)\n"

SEC25_DECL = (
    SEC25_MARKER + "\n"
    "extern uint16_t sbipTpMaxFrame;\n"
    "\n"
    + SEC25_ANCHOR_DECL
)

SEC25_ANCHOR = "    TpFrame* tpFrame = new TpFrame(cemiFrame);\n"

SEC25_NEW = (
    "    if (cemiFrame.telegramLengthtTP() > sbipTpMaxFrame)\n"
    "    {\n"
    "        print(\"sbip: frame of \");\n"
    "        print(cemiFrame.telegramLengthtTP());\n"
    "        print(\" octets not sent - the TP-UART takes \");\n"
    "        println(sbipTpMaxFrame);\n"
    "        dataConReceived(cemiFrame, false);\n"
    "        return false;\n"
    "    }\n"
    "\n"
    + SEC25_ANCHOR
)


def patch_tp_extended_frames():
    if apply_secure_edits(
        "tpuart_data_link_layer.cpp", SEC25_MARKER,
        ((SEC25_ANCHOR_DECL, SEC25_DECL), (SEC25_ANCHOR, SEC25_NEW)),
        "frames go to a TP-UART that cannot send them",
    ):
        print("patch_knx.py: TP frame length guard applied to tpuart_data_link_layer.cpp")


patch_tp_extended_frames()


# --------------------------------------------------------------------------
# 26. Tunnelling v2: the feature services
# --------------------------------------------------------------------------
#
# 03_08_04 3: TUNNELLING_FEATURE_GET and _SET read and write interface
# features of a tunnel (EMI type, device descriptor, bus connection state,
# manufacturer, the tunnel's own address, maximum APDU length), and
# TUNNELLING_FEATURE_INFO reports changes once the client enabled it.
# 03_08_09 2.5.1.1 makes tunnelling v2 mandatory for a secure router.
#
# The services share the tunnel's sequence counters with TUNNELLING_REQUEST
# in both directions (3.1), so they have to be handled where the stack keeps
# those counters. The values themselves come from the firmware through
# sbipTunnelFeatureHook (src/knx_link.cpp); feature 08, whether a tunnel gets
# INFO frames, belongs to the connection and lives here.

SEC26_MARKER = "// sbip: tunnelling v2 feature services (03_08_04 3)"

SEC26_ANCHOR_H_PUBLIC = "        bool isSentToTunnel(uint16_t address, bool isGrpAddr);\n#endif\n"

SEC26_H_PUBLIC = (
    "        bool isSentToTunnel(uint16_t address, bool isGrpAddr);\n"
    "        " + SEC26_MARKER + "\n"
    "        void sbipFeatureService(uint8_t* buffer, uint16_t length);\n"
    "        void sbipFeatureInfo(uint8_t feature, const uint8_t* value, uint8_t length, uint8_t channel = 0);\n"
    "        bool sbipSlotOpen(uint8_t slot) const { return slot < KNX_TUNNELING && tunnels[slot].ChannelId != 0; }\n"
    "        bool sbipConfigOpen() const\n"
    "        {\n"
    "            for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "                if (tunnels[i].ChannelId != 0 && tunnels[i].IsConfig)\n"
    "                    return true;\n"
    "            return false;\n"
    "        }\n"
    "#endif\n"
)

SEC26_ANCHOR_H_PRIVATE = "    uint8_t _lastChannelId = 0;\n"

SEC26_H_PRIVATE = (
    SEC26_ANCHOR_H_PRIVATE
    + "    // sbip: channel id of each tunnel that asked for INFO frames, 0 if none\n"
    "    uint8_t _sbipInfoChannel[KNX_TUNNELING] = {};\n"
    "    void sbipFeatureSend(KnxIpTunnelConnection* tun, uint16_t service, uint8_t feature,\n"
    "                         uint8_t second, const uint8_t* value, uint8_t length);\n"
)

SEC26_ANCHOR_CASE = (
    "        case TunnelingAck:\n"
    "        {\n"
    "            // Header, then structure length, channel id, sequence counter, status.\n"
)

SEC26_CASE = (
    "        " + SEC26_MARKER + "\n"
    "        case (KnxIpServiceType)0x0422: // TUNNELLING_FEATURE_GET\n"
    "        case (KnxIpServiceType)0x0424: // TUNNELLING_FEATURE_SET\n"
    "        {\n"
    "            sbipFeatureService(buffer, len);\n"
    "            break;\n"
    "        }\n"
    "\n"
    + SEC26_ANCHOR_CASE
)

SEC26_ANCHOR_CHANNEL = "    tun->ChannelId = _lastChannelId;\n"

SEC26_CHANNEL = (
    SEC26_ANCHOR_CHANNEL
    + "    _sbipInfoChannel[tun - tunnels] = 0; // 3.6.9: disabled on every new connection\n"
)

SEC26_ANCHOR_FUNCS = "void IpDataLinkLayer::enabled(bool value)\n"

SEC26_FUNCS = (
    "#ifdef KNX_TUNNELING\n"
    + SEC26_MARKER + "\n"
    "// Answers a feature of the tunnel in slot (PID 53 entry slot + 1) with\n"
    "// address tunnelAddress: the return code, the value in out/outLength, and\n"
    "// for a successful write of feature 06 the tunnel's new address. Defined\n"
    "// in src/knx_link.cpp.\n"
    "extern uint8_t (*sbipTunnelFeatureHook)(uint8_t slot, uint16_t tunnelAddress, uint8_t feature, bool set,\n"
    "                                        const uint8_t* value, uint8_t length,\n"
    "                                        uint8_t* out, uint8_t& outLength, uint16_t& newAddress);\n"
    "\n"
    "void IpDataLinkLayer::sbipFeatureSend(KnxIpTunnelConnection* tun, uint16_t service, uint8_t feature,\n"
    "                                      uint8_t second, const uint8_t* value, uint8_t length)\n"
    "{\n"
    "    uint8_t frame[32];\n"
    "    if (length > sizeof(frame) - 12)\n"
    "        return;\n"
    "\n"
    "    uint16_t total = 12 + length;\n"
    "    frame[0] = 0x06;\n"
    "    frame[1] = 0x10;\n"
    "    pushWord(service, frame + 2);\n"
    "    pushWord(total, frame + 4);\n"
    "    frame[6] = 4;\n"
    "    frame[7] = tun->ChannelId;\n"
    "    frame[8] = tun->SequenceCounter_S++;\n"
    "    frame[9] = 0;\n"
    "    frame[10] = feature;\n"
    "    frame[11] = second;\n"
    "    memcpy(frame + 12, value, length);\n"
    "\n"
    "    // Acknowledged like a tunnelling request, and counted like one.\n"
    "    sbipTunnelSentTo((uint8_t)(tun - tunnels), *tun);\n"
    "    _platform.sendBytesUniCast(tun->IpAddress, tun->PortData, frame, total);\n"
    "}\n"
    "\n"
    "void IpDataLinkLayer::sbipFeatureService(uint8_t* buffer, uint16_t length)\n"
    "{\n"
    "    // Header, connection header, feature identifier, reserved.\n"
    "    if (length < 12 || buffer[6] != 4)\n"
    "        return;\n"
    "\n"
    "    KnxIpTunnelConnection* tun = nullptr;\n"
    "\n"
    "    for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "        if (tunnels[i].ChannelId != 0 && tunnels[i].ChannelId == buffer[7])\n"
    "            tun = &tunnels[i];\n"
    "\n"
    "    // 3.5: an unknown channel is ignored - and a device management\n"
    "    // connection has no interface features.\n"
    "    if (tun == nullptr || tun->IsConfig)\n"
    "        return;\n"
    "\n"
    "    // 3.1: acknowledged and sequenced exactly like a TUNNELLING_REQUEST.\n"
    "    uint8_t sequence = buffer[8];\n"
    "    uint8_t ack[10] = {0x06, 0x10, 0x04, 0x21, 0x00, 0x0A, 0x04, tun->ChannelId, sequence, 0x00};\n"
    "\n"
    "    if (sequence == tun->SequenceCounter_R)\n"
    "    {\n"
    "        _platform.sendBytesUniCast(tun->IpAddress, tun->PortData, ack, sizeof(ack));\n"
    "        return;\n"
    "    }\n"
    "\n"
    "    if ((uint8_t)(sequence - 1) != tun->SequenceCounter_R)\n"
    "        return;\n"
    "\n"
    "    _platform.sendBytesUniCast(tun->IpAddress, tun->PortData, ack, sizeof(ack));\n"
    "    tun->SequenceCounter_R = sequence;\n"
    "\n"
    "    bool           set         = buffer[3] == 0x24;\n"
    "    uint8_t        feature     = buffer[10];\n"
    "    const uint8_t* value       = buffer + 12;\n"
    "    uint8_t        valueLength = (uint8_t)(length - 12);\n"
    "    uint8_t        out[16];\n"
    "    uint8_t        outLength   = 0;\n"
    "    uint16_t       newAddress  = 0;\n"
    "    uint8_t        rc;\n"
    "    uint8_t        slot        = (uint8_t)(tun - tunnels);\n"
    "\n"
    "    if (feature == 0x08)\n"
    "    {\n"
    "        // 3.6.9: Interface Feature Info service Enable, per connection.\n"
    "        if (!set)\n"
    "        {\n"
    "            out[0] = _sbipInfoChannel[slot] == tun->ChannelId ? 1 : 0;\n"
    "            outLength = 1;\n"
    "            rc = 0x00;\n"
    "        }\n"
    "        else if (valueLength != 1 || value[0] > 1)\n"
    "        {\n"
    "            rc = valueLength != 1 ? 0xFE : 0xF8; // E_DATA_TYPE_CONFLICT, E_DATA_VOID\n"
    "            outLength = valueLength < sizeof(out) ? valueLength : sizeof(out);\n"
    "            memcpy(out, value, outLength);\n"
    "        }\n"
    "        else\n"
    "        {\n"
    "            _sbipInfoChannel[slot] = value[0] ? tun->ChannelId : 0;\n"
    "            out[0] = value[0];\n"
    "            outLength = 1;\n"
    "            rc = 0x00;\n"
    "        }\n"
    "    }\n"
    "    else if (sbipTunnelFeatureHook != nullptr)\n"
    "    {\n"
    "        rc = sbipTunnelFeatureHook(slot, tun->IndividualAddress, feature, set, value, valueLength,\n"
    "                                   out, outLength, newAddress);\n"
    "    }\n"
    "    else\n"
    "    {\n"
    "        rc = 0xFD; // E_ADDRESS_VOID\n"
    "    }\n"
    "\n"
    "    // 3.3: a new value applies before the response leaves.\n"
    "    if (rc == 0x00 && newAddress != 0)\n"
    "        tun->IndividualAddress = newAddress;\n"
    "\n"
    "    sbipFeatureSend(tun, 0x0423, feature, rc, out, outLength);\n"
    "\n"
    "    // 3.6.7: the moment the new address is in effect.\n"
    "    if (rc == 0x00 && newAddress != 0)\n"
    "        sbipFeatureInfo(0x06, out, outLength, tun->ChannelId);\n"
    "}\n"
    "\n"
    "void IpDataLinkLayer::sbipFeatureInfo(uint8_t feature, const uint8_t* value, uint8_t length, uint8_t channel)\n"
    "{\n"
    "    for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "    {\n"
    "        KnxIpTunnelConnection* tun = &tunnels[i];\n"
    "\n"
    "        if (tun->ChannelId == 0 || tun->IsConfig || _sbipInfoChannel[i] != tun->ChannelId)\n"
    "            continue;\n"
    "\n"
    "        if (channel != 0 && tun->ChannelId != channel)\n"
    "            continue;\n"
    "\n"
    "        sbipFeatureSend(tun, 0x0425, feature, 0, value, length);\n"
    "    }\n"
    "}\n"
    "#endif\n"
    "\n"
    + SEC26_ANCHOR_FUNCS
)


SEC26_ANCHOR_CEMI = (
    "        new DataProperty( PID_ADD_INFO_TYPES, false, PDT_ENUM8, 1, ReadLv3 | WriteLv0, (uint8_t)0x02)\n"
)

SEC26_CEMI = (
    "        new DataProperty( PID_ADD_INFO_TYPES, false, PDT_ENUM8, 1, ReadLv3 | WriteLv0, (uint8_t)0x02),\n"
    "        " + SEC26_MARKER + "\n"
    "        // 03_05_01 4.13: what a tunnel may send to the medium, and what the\n"
    "        // device takes itself. Set by the firmware at start; volatile, the\n"
    "        // object is part of the memory image.\n"
    "        new VolatileDataProperty( PID_MAX_INTERFACE_APDU_LENGTH, false, PDT_UNSIGNED_INT, 1, ReadLv3 | WriteLv0, (uint16_t)15),\n"
    "        new VolatileDataProperty( PID_MAX_LOCAL_APDU_LENGTH, false, PDT_UNSIGNED_INT, 1, ReadLv3 | WriteLv0, (uint16_t)15)\n"
)


def patch_tunnelling_features():
    done = []

    if apply_secure_edits(
        "cemi_server_object.cpp", SEC26_MARKER,
        ((SEC26_ANCHOR_CEMI, SEC26_CEMI),),
        "the cEMI server object has no PID_MAX_INTERFACE_APDU_LENGTH",
    ):
        done.append("cemi_server_object.cpp")

    if apply_secure_edits(
        "ip_data_link_layer.h", SEC26_MARKER,
        ((SEC26_ANCHOR_H_PUBLIC, SEC26_H_PUBLIC), (SEC26_ANCHOR_H_PRIVATE, SEC26_H_PRIVATE)),
        "tunnelling feature services are NOT declared",
    ):
        done.append("ip_data_link_layer.h")

    if apply_secure_edits(
        "ip_data_link_layer.cpp", SEC26_MARKER,
        ((SEC26_ANCHOR_CASE, SEC26_CASE),
         (SEC26_ANCHOR_CHANNEL, SEC26_CHANNEL),
         (SEC26_ANCHOR_FUNCS, SEC26_FUNCS)),
        "tunnelling feature services are NOT answered",
    ):
        done.append("ip_data_link_layer.cpp")

    if done:
        print("patch_knx.py: tunnelling v2 feature services applied to %s" % ", ".join(done))


patch_tunnelling_features()


# --------------------------------------------------------------------------
# 27. KNX IP System Broadcast
# --------------------------------------------------------------------------
#
# 03_08_09 2.5.1.1 makes KNX IP System Broadcast (AN183, integrated into
# 03_05_01 4.5.16 and 03_03_07) mandatory for a secure router. The frames
# themselves - ROUTING_SYSTEM_BROADCAST on 224.0.23.12, never wrapped - are
# handled in src/knxip_shim.cpp, which hands the stack a plain broadcast.
# Three things need the stack:
#
#  - PID_IP_SBC_CONTROL (120) in the router object exists, but takes the
#    mode from the wrong octet, answers in the wrong format and never falls
#    back. It now asks the firmware (03_05_01 4.5.16.1).
#  - The coupler handled system broadcast services (A_SystemNetwork-
#    Parameter_Read, A_DomainAddressSerialNumber_Write, ...) locally and
#    then returned: they never crossed it. They are routed now like any
#    broadcast.
#  - A system broadcast from IP may only reach TP if it is one of the few
#    services meant to (conformance tests 2.4.6 - 2.4.8); the coupler asks
#    before it routes a broadcast that came from IP.
#  - A_DomainAddressSerialNumber_Write carries 4 octets for a plain and 21
#    for a secured IP domain address; the BAU is told how many. And if it
#    came secured, the secure application layer hands it to the broadcast
#    handler, which drops it: it goes to the system broadcast one instead.

SEC27_MARKER = "// sbip: KNX IP System Broadcast (AN183)"

SEC27_RO_ANCHOR_INC = '#include "function_property.h"\n'

SEC27_RO_INC = (
    SEC27_RO_ANCHOR_INC
    + "\n"
    + SEC27_MARKER + "\n"
    "extern void (*sbipIpSbcHook)(bool command, uint8_t* data, uint8_t length,\n"
    "                             uint8_t* result, uint8_t& resultLength);\n"
)

SEC27_RO_ANCHOR = (
    "    if (isCommand)\n"
    "    {\n"
    "        _ipSbcRoutingEnabled = (data[0] == 1) ? true : false;\n"
    "    }\n"
    "\n"
    "    resultData[0] = ReturnCodes::Success;\n"
    "    resultData[1] = _ipSbcRoutingEnabled ? 1 : 0;\n"
    "    resultLength = 2;\n"
)

SEC27_RO_NEW = (
    "    if (sbipIpSbcHook != nullptr)\n"
    "    {\n"
    "        sbipIpSbcHook(isCommand, data, length, resultData, resultLength);\n"
    "        return;\n"
    "    }\n"
    "\n"
    "    resultData[0] = ReturnCodes::GenericError;\n"
    "    resultLength = 1;\n"
)

SEC27_NLC_ANCHOR_DECL = (
    "void NetworkLayerCoupler::broadcastIndication(AckType ack, FrameFormat format, NPDU& npdu,"
    " Priority priority, uint16_t source, uint8_t srcIfIdx)\n"
)

SEC27_NLC_DECL = (
    SEC27_MARKER + "\n"
    "// Whether a broadcast that came from IP may go on to TP, see src/knxip_shim.cpp.\n"
    "extern bool (*sbipBroadcastRouteHook)(bool fromPrimary);\n"
    "\n"
    + SEC27_NLC_ANCHOR_DECL
)

SEC27_NLC_ANCHOR = (
    "    // Route to other interface\n"
    "    if (!(lcconfig & LCCONFIG::BROADCAST_LOCK))\n"
    "        sendMsgHopCount(ack, GroupAddress, 0, npdu, priority, Broadcast, srcIfIdx, source);\n"
)

SEC27_NLC_NEW = (
    "    // Route to other interface\n"
    "    if (!(lcconfig & LCCONFIG::BROADCAST_LOCK) &&\n"
    "            (sbipBroadcastRouteHook == nullptr || sbipBroadcastRouteHook(srcIfIdx == kPrimaryIfIndex)))\n"
    "        sendMsgHopCount(ack, GroupAddress, 0, npdu, priority, Broadcast, srcIfIdx, source);\n"
)

SEC27_NLC_ANCHOR_SBC = (
    "            npdu.frame().systemBroadcast(SysBroadcast);\n"
    "            if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "                _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "            return;\n"
    "        }\n"
    "\n"
    "        if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "            _transportLayer.dataBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
)

SEC27_NLC_SBC = (
    "            npdu.frame().systemBroadcast(SysBroadcast);\n"
    "            if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "                _transportLayer.dataSystemBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
    "            // ... and routed on like any broadcast: the stack returned\n"
    "            // here, so no system broadcast service ever crossed the\n"
    "            // coupler (conformance tests 2.4.3, 2.4.4, 2.4.6).\n"
    "        }\n"
    "        else if (sbipManagementAllowed(srcIfIdx, source, false))\n"
    "            _transportLayer.dataBroadcastIndication(hopType, priority, source, npdu.tpdu());\n"
)

SEC27_AL_ANCHOR_DECL = (
    "void ApplicationLayer::dataSystemBroadcastIndication(HopCountType hopType, Priority priority,"
    " uint16_t source, APDU& apdu)\n"
)

SEC27_AL_DECL = (
    SEC27_MARKER + "\n"
    "// Octets of the domain address in the A_DomainAddressSerialNumber_Write\n"
    "// being handed to the BAU: 4 plain, 21 with routing security, 6 on RF.\n"
    "uint8_t sbipDomainAddressLength = 0;\n"
    "\n"
    + SEC27_AL_ANCHOR_DECL
)

SEC27_AL_ANCHOR_DOA = (
    "            const uint8_t* domainAddress = &data[7];\n"
    "            _bau.domainAddressSerialNumberWriteIndication(priority, hopType, secCtrl, domainAddress, knxSerialNumber);\n"
)

SEC27_AL_DOA = (
    "            const uint8_t* domainAddress = &data[7];\n"
    "            sbipDomainAddressLength = apdu.length() > 7 ? apdu.length() - 7 : 0;\n"
    "            _bau.domainAddressSerialNumberWriteIndication(priority, hopType, secCtrl, domainAddress, knxSerialNumber);\n"
)

SEC27_AL_ANCHOR_BC = (
    "    switch (apdu.type())\n"
    "    {\n"
    "        case IndividualAddressWrite:\n"
    "        {\n"
    "            uint16_t newAddress;\n"
    "            popWord(newAddress, data + 1);\n"
    "            _bau.individualAddressWriteIndication(hopType, secCtrl, newAddress);\n"
)

SEC27_AL_BC = (
    "    // A secured system broadcast service arrives here, unwrapped by the\n"
    "    // secure application layer: its handler is the system broadcast one.\n"
    "    if (secCtrl.dataSecurity != None &&\n"
    "            (apdu.type() == DomainAddressSerialNumberWrite || apdu.type() == SystemNetworkParameterRead))\n"
    "    {\n"
    "        ApplicationLayer::dataSystemBroadcastIndication(hopType, priority, source, apdu, secCtrl);\n"
    "        return;\n"
    "    }\n"
    "\n"
    + SEC27_AL_ANCHOR_BC
)


def patch_ip_system_broadcast():
    done = []

    if apply_secure_edits(
        "router_object.cpp", SEC27_MARKER,
        ((SEC27_RO_ANCHOR_INC, SEC27_RO_INC), (SEC27_RO_ANCHOR, SEC27_RO_NEW)),
        "PID_IP_SBC_CONTROL keeps its wrong format and never falls back",
    ):
        done.append("router_object.cpp")

    if apply_secure_edits(
        "network_layer_coupler.cpp", SEC27_MARKER,
        ((SEC27_NLC_ANCHOR_DECL, SEC27_NLC_DECL),
         (SEC27_NLC_ANCHOR_SBC, SEC27_NLC_SBC),
         (SEC27_NLC_ANCHOR, SEC27_NLC_NEW)),
        "any IP system broadcast is routed to TP",
    ):
        done.append("network_layer_coupler.cpp")

    if apply_secure_edits(
        "application_layer.cpp", SEC27_MARKER,
        ((SEC27_AL_ANCHOR_DECL, SEC27_AL_DECL),
         (SEC27_AL_ANCHOR_DOA, SEC27_AL_DOA),
         (SEC27_AL_ANCHOR_BC, SEC27_AL_BC)),
        "domain address writes do NOT reach the device",
    ):
        done.append("application_layer.cpp")

    if done:
        print("patch_knx.py: KNX IP System Broadcast applied to %s" % ", ".join(done))


patch_ip_system_broadcast()


# --------------------------------------------------------------------------
# 28. Device management v2: the cEMI transport layer, function properties
# --------------------------------------------------------------------------
#
# 03_08_03 2.6 and 03_08_09 2.5.1.1: over a KNXnet/IP device management
# connection the device takes cEMI T_Data_Connected.req (41h) and
# T_Data_Individual.req (4Ah) into its own application layer, as over a
# transport layer connection, and answers with T_Data_Connected.ind (89h)
# and T_Data_Individual.ind (94h) (03_06_03 4.1.6). The connection opens
# with the device management connection and closes with it.
#
# Secured, the frames have no addresses and no transport layer sequence
# number; those fields are 0 in B0 and the counter blocks (AN158
# 2.2.1.1.3.2, AN203).
#
# M_FuncPropCommand.req and M_FuncPropStateRead.req (03_06_03 4.1.7.4) are
# mandatory for device management v1 already; the stack prints "not
# implemented". Both go to the firmware (src/knx_link.cpp), with the
# transport layer frames.

SEC28_MARKER = "// sbip: cEMI transport layer, device management v2 (03_08_03 2.6)"

SEC28_TLH_ANCHOR_PUBLIC = "        void connectionTimeoutIndication();\n"

SEC28_TLH_PUBLIC = (
    "        " + SEC28_MARKER + "\n"
    "        void sbipLocalOpen();\n"
    "        void sbipLocalClose();\n"
    "        void sbipLocalData(bool connected, APDU& apdu);\n"
    "        bool sbipLocalActive() const { return _sbipLocal; }\n"
    + SEC28_TLH_ANCHOR_PUBLIC
)

SEC28_TLH_ANCHOR_PRIVATE = "        uint16_t _connectionAddress = 0;\n"

SEC28_TLH_PRIVATE = (
    SEC28_TLH_ANCHOR_PRIVATE
    + "        bool _sbipLocal = false; // connected over the cEMI transport layer\n"
)

SEC28_TL_ANCHOR_INC = '#include "bits.h"\n'

SEC28_TL_INC = (
    SEC28_TL_ANCHOR_INC
    + "\n"
    + SEC28_MARKER + "\n"
    "// Sends an APDU to the device management client, see src/knx_link.cpp.\n"
    "extern void (*sbipLocalTransportSend)(bool connected, APDU& apdu);\n"
)

SEC28_TL_ANCHOR_IND_REQ = (
    "void TransportLayer::dataIndividualRequest(AckType ack, HopCountType hopType, Priority priority,"
    " uint16_t destination, APDU& apdu)\n"
    "{\n"
)

SEC28_TL_IND_REQ = (
    SEC28_TL_ANCHOR_IND_REQ
    + "    // The local client has no address; the answer to it goes back the\n"
    "    // way it came.\n"
    "    if (_sbipLocal && destination == 0)\n"
    "    {\n"
    "        if (sbipLocalTransportSend)\n"
    "            sbipLocalTransportSend(false, apdu);\n"
    "        return;\n"
    "    }\n"
    "\n"
)

SEC28_TL_ANCHOR_CONN = (
    "void TransportLayer::connectRequest(uint16_t destination, Priority priority)\n"
    "{\n"
)

SEC28_TL_CONN = (
    SEC28_TL_ANCHOR_CONN
    + "    if (_sbipLocal)\n"
    "        return; // held by the local client\n"
    "\n"
)

SEC28_TL_ANCHOR_DISC = (
    "void TransportLayer::disconnectRequest(uint16_t tsap, Priority priority)\n"
    "{\n"
)

SEC28_TL_DISC = (
    SEC28_TL_ANCHOR_DISC
    + "    if (_sbipLocal)\n"
    "        return; // ends with the device management connection only\n"
    "\n"
)

SEC28_TL_ANCHOR_DATA = (
    "void TransportLayer::dataConnectedRequest(uint16_t tsap, Priority priority, APDU& apdu)\n"
    "{\n"
)

SEC28_TL_DATA = (
    SEC28_TL_ANCHOR_DATA
    + "    // 03_08_03 2.6.1.4: confirmed once it is handed to KNXnet/IP.\n"
    "    if (_sbipLocal)\n"
    "    {\n"
    "        if (sbipLocalTransportSend)\n"
    "            sbipLocalTransportSend(true, apdu);\n"
    "        _applicationLayer.dataConnectedConfirm(tsap);\n"
    "        return;\n"
    "    }\n"
    "\n"
)

SEC28_TL_ANCHOR_FUNCS = "void TransportLayer::connectionTimeoutIndication()\n"

SEC28_TL_FUNCS = (
    SEC28_MARKER + "\n"
    "void TransportLayer::sbipLocalOpen()\n"
    "{\n"
    "    if (_sbipLocal)\n"
    "        return;\n"
    "\n"
    "    // A connection from the bus gives way.\n"
    "    if (_currentState != Closed)\n"
    "    {\n"
    "        _currentState = Closed;\n"
    "        A6(_connectionAddress);\n"
    "    }\n"
    "\n"
    "    _sbipLocal = true;\n"
    "    _currentState = OpenIdle;\n"
    "    _connectionAddress = 0;\n"
    "    _seqNoSend = 0;\n"
    "    _seqNoRecv = 0;\n"
    "    disableConnectionTimeout();\n"
    "    disableAckTimeout();\n"
    "    _applicationLayer.connectIndication(0);\n"
    "}\n"
    "\n"
    "void TransportLayer::sbipLocalClose()\n"
    "{\n"
    "    if (!_sbipLocal)\n"
    "        return;\n"
    "\n"
    "    _sbipLocal = false;\n"
    "    _currentState = Closed;\n"
    "    _applicationLayer.disconnectIndication(0);\n"
    "}\n"
    "\n"
    "void TransportLayer::sbipLocalData(bool connected, APDU& apdu)\n"
    "{\n"
    "    if (!_sbipLocal)\n"
    "        return;\n"
    "\n"
    "    if (connected)\n"
    "        _applicationLayer.dataConnectedIndication(SystemPriority, 0, apdu);\n"
    "    else\n"
    "        _applicationLayer.dataIndividualIndication(NetworkLayerParameter, SystemPriority, 0, apdu);\n"
    "}\n"
    "\n"
    + SEC28_TL_ANCHOR_FUNCS
)

SEC28_SAL_ANCHOR_SECURE = (
    "                                    uint8_t* apdu, uint16_t apduLength, const SecurityControl& secCtrl, bool systemBcast)\n"
    "{\n"
    "    bool toolAccess = secCtrl.toolAccess;\n"
)

SEC28_SAL_SECURE = (
    "                                    uint8_t* apdu, uint16_t apduLength, const SecurityControl& secCtrl, bool systemBcast)\n"
    "{\n"
    "    " + SEC28_MARKER + "\n"
    "    // Towards the local client: no addresses, no sequence number in B0.\n"
    "    if (_transportLayer->sbipLocalActive() && dstAddr == 0 && !dstAddrIsGroupAddr)\n"
    "    {\n"
    "        srcAddr = 0;\n"
    "        tpci &= 0x03;\n"
    "    }\n"
    "\n"
    "    bool toolAccess = secCtrl.toolAccess;\n"
)

SEC28_SAL_ANCHOR_SYNC = (
    "        // ignore sync.reqs not addressed to us\n"
    "        if (!memcmp(knxSerialNumber, _deviceObj.propertyData(PID_SERIAL_NUMBER), 6))\n"
    "        {\n"
    "            uint8_t emptySerialNumber[6] = {0};\n"
    "\n"
    "            if (systemBroadcast || dstAddr != _deviceObj.individualAddress() || !memcmp(knxSerialNumber, emptySerialNumber, 6))\n"
    "                return false;\n"
    "        }\n"
)

# Upstream compared the serial number the wrong way round: a sync.req that
# names our serial number by broadcast - the one ETS sends before it assigns
# the address securely - was dropped, and ETS reported the device as secured
# with an unknown key. See KNXSTACK.md 23.
SEC28_SAL_SYNC = (
    "        // sbip: which sync.reqs are ours. By broadcast: only with our serial\n"
    "        // number. To an individual address: only ours, with our serial number\n"
    "        // or none. The local client has no address, but there is no one else\n"
    "        // it could mean.\n"
    "        {\n"
    "            uint8_t emptySerialNumber[6] = {0};\n"
    "            bool ourSerial = !memcmp(knxSerialNumber, _deviceObj.propertyData(PID_SERIAL_NUMBER), 6);\n"
    "            bool noSerial = !memcmp(knxSerialNumber, emptySerialNumber, 6);\n"
    "            bool local = _transportLayer->sbipLocalActive() && srcAddr == 0 && dstAddr == 0;\n"
    "            bool broadcast = dstAddrIsGroupAddr && dstAddr == 0;\n"
    "\n"
    "            if (!local && (broadcast ? !ourSerial\n"
    "                           : dstAddrIsGroupAddr || dstAddr != _deviceObj.individualAddress() || !(ourSerial || noSerial)))\n"
    "                return false;\n"
    "        }\n"
)

SEC28_CEMI_ANCHOR_DECL = "void CemiServer::frameReceived(CemiFrame& frame)\n"

SEC28_CEMI_DECL = (
    SEC28_MARKER + "\n"
    "// Function properties and the transport layer frames, see src/knx_link.cpp.\n"
    "extern bool (*sbipCemiServiceHook)(CemiFrame& frame);\n"
    "\n"
    + SEC28_CEMI_ANCHOR_DECL
)

SEC28_CEMI_ANCHOR_SWITCH = (
    "    switch (frame.messageCode())\n"
    "    {\n"
    "        case L_data_req:\n"
    "        {\n"
    "            handleLData(frame);\n"
)

SEC28_CEMI_SWITCH = (
    "    switch ((uint8_t)frame.messageCode())\n"
    "    {\n"
    "        case 0xF8: // M_FuncPropCommand.req\n"
    "        case 0xF9: // M_FuncPropStateRead.req\n"
    "        case 0x41: // T_Data_Connected.req\n"
    "        case 0x4A: // T_Data_Individual.req\n"
    "            // 03_08_03 2.6.1.2: without support a transport layer frame is\n"
    "            // ignored - only the KNXnet/IP acknowledgement goes back.\n"
    "            if (sbipCemiServiceHook != nullptr && sbipCemiServiceHook(frame))\n"
    "                return;\n"
    "            break;\n"
    "    }\n"
    "\n"
    + SEC28_CEMI_ANCHOR_SWITCH
)


def patch_cemi_transport_layer():
    done = []

    if apply_secure_edits(
        "transport_layer.h", SEC28_MARKER,
        ((SEC28_TLH_ANCHOR_PUBLIC, SEC28_TLH_PUBLIC), (SEC28_TLH_ANCHOR_PRIVATE, SEC28_TLH_PRIVATE)),
        "the cEMI transport layer is NOT declared",
    ):
        done.append("transport_layer.h")

    if apply_secure_edits(
        "transport_layer.cpp", SEC28_MARKER,
        ((SEC28_TL_ANCHOR_INC, SEC28_TL_INC),
         (SEC28_TL_ANCHOR_IND_REQ, SEC28_TL_IND_REQ),
         (SEC28_TL_ANCHOR_CONN, SEC28_TL_CONN),
         (SEC28_TL_ANCHOR_DISC, SEC28_TL_DISC),
         (SEC28_TL_ANCHOR_DATA, SEC28_TL_DATA),
         (SEC28_TL_ANCHOR_FUNCS, SEC28_TL_FUNCS)),
        "the cEMI transport layer is NOT available",
    ):
        done.append("transport_layer.cpp")

    if apply_secure_edits(
        "secure_application_layer.cpp", SEC28_MARKER,
        ((SEC28_SAL_ANCHOR_SECURE, SEC28_SAL_SECURE), (SEC28_SAL_ANCHOR_SYNC, SEC28_SAL_SYNC)),
        "data security over the cEMI transport layer uses the wrong B0",
    ):
        done.append("secure_application_layer.cpp")

    if apply_secure_edits(
        "cemi_server.cpp", SEC28_MARKER,
        ((SEC28_CEMI_ANCHOR_DECL, SEC28_CEMI_DECL), (SEC28_CEMI_ANCHOR_SWITCH, SEC28_CEMI_SWITCH)),
        "function properties and transport layer frames over cEMI are NOT answered",
    ):
        done.append("cemi_server.cpp")

    if done:
        print("patch_knx.py: cEMI transport layer and function properties applied to %s" % ", ".join(done))


patch_cemi_transport_layer()


# --------------------------------------------------------------------------
# 29. Say which tunnel closes, and why
# --------------------------------------------------------------------------
#
# KnxIpTunnelConnection::Reset() logs "Close Tunnel-Connection[?]": the
# connection does not know its slot, so a literal question mark stands in for
# it, and the reason is not given at all. "New Tunnel-Connection[0]" names the
# slot, so the two lines did not match up. Reset() now only clears; the three
# callers in ip_data_link_layer.cpp know slot and reason and log the close in
# the same form as the open, with channel and tunnel address.

SEC29_MARKER = "// sbip: the caller logs the close, it knows slot and reason"

SEC29_ANCHOR_RESET = (
    "void KnxIpTunnelConnection::Reset()\n"
    "{\n"
    "    print(\"Close Tunnel-Connection[\");\n"
    "    print(\"?\");\n"
    "    print(\"], Channel: 0x\");\n"
    "    println(ChannelId, 16);\n"
    "\n"
)

SEC29_RESET = (
    "void KnxIpTunnelConnection::Reset()\n"
    "{\n"
    "    " + SEC29_MARKER + "\n"
)

SEC29_DLL_MARKER = "// sbip: log a tunnel close with slot and reason"

SEC29_ANCHOR_HELPER = (
    "void IpDataLinkLayer::sendFrameToTunnel(KnxIpTunnelConnection* tunnel,"
    " CemiFrame& frame)\n"
)

SEC29_HELPER = (
    SEC29_DLL_MARKER + "\n"
    "static void sbipLogTunnelClose(int slot, const KnxIpTunnelConnection& tunnel, const char* reason)\n"
    "{\n"
    "    print(\"Close Tunnel-Connection[\");\n"
    "    print(slot);\n"
    "    print(\"], Channel: 0x\");\n"
    "    print(tunnel.ChannelId, 16);\n"
    "    print(\" PA: \");\n"
    "    print(tunnel.IndividualAddress >> 12);\n"
    "    print(\".\");\n"
    "    print((tunnel.IndividualAddress >> 8) & 0xF);\n"
    "    print(\".\");\n"
    "    print(tunnel.IndividualAddress & 0xFF);\n"
    "    print(\" (\");\n"
    "    print(reason);\n"
    "    println(\")\");\n"
    "}\n"
    "\n"
    + SEC29_ANCHOR_HELPER
)

SEC29_ANCHOR_HEARTBEAT = "                tunnels[i].Reset();\n"

SEC29_HEARTBEAT = (
    "                sbipLogTunnelClose(i, tunnels[i], \"no heartbeat for 120 s\");\n"
    + SEC29_ANCHOR_HEARTBEAT
)

SEC29_ANCHOR_TAKEOVER = "                tunnels[firstResAndOccTunnel].Reset();\n"

SEC29_TAKEOVER = (
    "                sbipLogTunnelClose(firstResAndOccTunnel, tunnels[firstResAndOccTunnel],\n"
    "                                   \"slot taken over by a new connection\");\n"
    + SEC29_ANCHOR_TAKEOVER
)

SEC29_ANCHOR_DISCONNECT = "    tun->Reset();\n}\n"

SEC29_DISCONNECT = (
    "    sbipLogTunnelClose((int)(tun - tunnels), *tun, \"disconnect request\");\n"
    + SEC29_ANCHOR_DISCONNECT
)


def patch_tunnel_close_log():
    done = []
    if apply_secure_edits(
        "knx_ip_tunnel_connection.cpp", SEC29_MARKER,
        ((SEC29_ANCHOR_RESET, SEC29_RESET),),
        "the tunnel close keeps logging slot \"?\"",
    ):
        done.append("knx_ip_tunnel_connection.cpp")
    if apply_secure_edits(
        "ip_data_link_layer.cpp", SEC29_DLL_MARKER,
        ((SEC29_ANCHOR_HELPER, SEC29_HELPER),
         (SEC29_ANCHOR_HEARTBEAT, SEC29_HEARTBEAT),
         (SEC29_ANCHOR_TAKEOVER, SEC29_TAKEOVER),
         (SEC29_ANCHOR_DISCONNECT, SEC29_DISCONNECT)),
        "a tunnel close is not logged",
    ):
        done.append("ip_data_link_layer.cpp")
    if done:
        print("patch_knx.py: tunnel close log with slot and reason applied to %s" % ", ".join(done))


patch_tunnel_close_log()


# --------------------------------------------------------------------------
# 30. The KNX UART at the rate the TP-UART was switched to
# --------------------------------------------------------------------------
#
# Esp32Platform::setupUart() opens the port at 19200 baud, fixed. The TP-UART
# 2 emulator from 0.11 on can run faster and without pacing (U_EmuConfigure,
# see src/lpc_isp.cpp); at 19200 baud with two octets per frame octet the
# UART took about a third of each request/response cycle of the Selfbus
# updater. src/knx_link.cpp keeps the rate in sbipTpBaud and sets it before
# the port is opened.

SEC30_MARKER = "// sbip: the KNX UART runs at sbipTpBaud"

SEC30_ANCHOR = (
    "void Esp32Platform::setupUart()\n"
    "{\n"
    "    _knxSerial->begin(19200, SERIAL_8E1, _rxPin, _txPin);\n"
)

SEC30_NEW = (
    SEC30_MARKER + "\n"
    "extern uint32_t sbipTpBaud;\n"
    "\n"
    "void Esp32Platform::setupUart()\n"
    "{\n"
    "    _knxSerial->begin(sbipTpBaud, SERIAL_8E1, _rxPin, _txPin);\n"
)


def patch_tp_baud():
    if apply_secure_edits(
        "../esp32_platform.cpp", SEC30_MARKER,
        ((SEC30_ANCHOR, SEC30_NEW),),
        "the KNX UART stays at 19200 baud",
    ):
        print("patch_knx.py: KNX UART rate applied to esp32_platform.cpp")


patch_tp_baud()


# --------------------------------------------------------------------------
# 31. Security Proxy (AN192 v06)
# --------------------------------------------------------------------------
#
# AN192 lets a coupler translate group communication between a side where a
# group address is secured and one where it is plain, and block
# point-to-point and broadcast traffic onto a side unless the tool opens it
# for a minute. All of that lives in the firmware (src/knx_proxy_core.cpp,
# src/knx_security_proxy.cpp); the stack needs three openings:
#
#  - PID 80 - 84 in the router object. Mask 091A has a single one, which
#    AN192 2.3.1 makes the primary side's; the secondary side's second
#    router object comes from the firmware (SbipBau). Callback and function
#    properties save nothing, so the memory image stays as it was - the same
#    reasoning as patch 19.
#  - NetworkLayerCoupler::sendMsgHopCount(), once every routing rule has
#    said yes: the firmware may let the frame pass, replace it by its
#    decrypted or secured form, or drop it (AN192 2.2.2.3 - 2.2.2.6). Only
#    routed frames come by here, never the coupler's own (2.3.1.4.4).
#  - The sequence number of the secure application layer: a frame the proxy
#    secures counts on the device's one sending counter (AN192 2.2.2.3,
#    "the proxy's own Data Security SeqNr").

SEC31_MARKER = "// sbip: Security Proxy (AN192), see src/knx_security_proxy.cpp"

SEC31_RO_ANCHOR_INC = '#include "function_property.h"\n'

SEC31_RO_INC = (
    SEC31_RO_ANCHOR_INC
    + "\n"
    + SEC31_MARKER + "\n"
    "extern uint8_t (*sbipProxyRead)(uint8_t side, uint8_t pid, uint16_t start, uint8_t count, uint8_t* data);\n"
    "extern uint8_t (*sbipProxyWrite)(uint8_t side, uint8_t pid, uint16_t start, uint8_t count, const uint8_t* data);\n"
    "extern void (*sbipProxyFunction)(uint8_t side, bool command, uint8_t pid, uint8_t* data, uint8_t length,\n"
    "                                 uint8_t* result, uint8_t& resultLength);\n"
)

SEC31_RO_ANCHOR = (
    "        new DataProperty( PID_MAX_APDU_LENGTH_ROUTER, false, PDT_UNSIGNED_INT, 1, ReadLv3 | WriteLv0, maxApduSize ),\n"
    "    };\n"
)


def sec31_data(pid, pdt, count):
    return (
        "        new CallbackProperty<RouterObject>(this, (PropertyID)%d, true, %s, %s, ReadLv3 | WriteLv3,\n"
        "            [](RouterObject*, uint16_t start, uint8_t count, uint8_t* data) -> uint8_t\n"
        "            { return sbipProxyRead ? sbipProxyRead(0, %d, start, count, data) : 0; },\n"
        "            [](RouterObject*, uint16_t start, uint8_t count, const uint8_t* data) -> uint8_t\n"
        "            { return sbipProxyWrite ? sbipProxyWrite(0, %d, start, count, data) : 0; }),\n"
        % (pid, pdt, count, pid, pid)
    )


def sec31_function(pid):
    return (
        "        new FunctionProperty<RouterObject>(this, (PropertyID)%d,\n"
        "            [](RouterObject*, uint8_t* data, uint8_t length, uint8_t* result, uint8_t& resultLength) -> void\n"
        "            { if (sbipProxyFunction) sbipProxyFunction(0, true, %d, data, length, result, resultLength); else resultLength = 0; },\n"
        "            [](RouterObject*, uint8_t* data, uint8_t length, uint8_t* result, uint8_t& resultLength) -> void\n"
        "            { if (sbipProxyFunction) sbipProxyFunction(0, false, %d, data, length, result, resultLength); else resultLength = 0; }),\n"
        % (pid, pid, pid)
    )


# 128 elements: knxproxy::MAX_GROUP_KEYS in src/knx_proxy_core.h.
SEC31_RO_NEW = (
    "        new DataProperty( PID_MAX_APDU_LENGTH_ROUTER, false, PDT_UNSIGNED_INT, 1, ReadLv3 | WriteLv0, maxApduSize ),\n"
    "#ifdef USE_DATASECURE\n"
    "        " + SEC31_MARKER + "\n"
    + sec31_data(80, "PDT_BITSET8", "1")
    + sec31_data(81, "PDT_GENERIC_19", "128")
    + sec31_data(82, "PDT_BITSET8", "1")
    + sec31_function(83)
    + sec31_function(84).rstrip(",\n") + "\n"
    "#endif\n"
    "    };\n"
)

SEC31_NLC_ANCHOR_DECL = (
    "void NetworkLayerCoupler::sendMsgHopCount(AckType ack, AddressType addrType, uint16_t destination,"
    " NPDU& npdu, Priority priority,\n"
)

SEC31_NLC_DECL = (
    SEC31_MARKER + "\n"
    "// Returns the frame to send - npdu itself or its translation - or null to drop it.\n"
    "extern NPDU* (*sbipProxyRouteHook)(AddressType addrType, uint16_t destination, bool systemBroadcast,\n"
    "                                   NPDU& npdu, uint16_t& source, bool fromPrimary);\n"
    "\n"
    + SEC31_NLC_ANCHOR_DECL
)

SEC31_NLC_ANCHOR = (
    "    _netLayerEntities[interfaceIndex].sendDataRequest(npdu, ack, destination, source, priority,"
    " addrType, broadcastType, doNotRepeat);\n"
)

SEC31_NLC_NEW = (
    "    // sbip: the Security Proxy has the last word on a routed frame\n"
    "    NPDU* sbipOut = &npdu;\n"
    "\n"
    "    if (sbipProxyRouteHook != nullptr)\n"
    "    {\n"
    "        bool sbipSystem = broadcastType == SysBroadcast || npdu.frame().systemBroadcast() == SysBroadcast;\n"
    "        sbipOut = sbipProxyRouteHook(addrType, destination, sbipSystem, npdu, source,\n"
    "                                     sourceInterfaceIndex == kPrimaryIfIndex);\n"
    "\n"
    "        if (sbipOut == nullptr)\n"
    "            return;\n"
    "    }\n"
    "\n"
    "    _netLayerEntities[interfaceIndex].sendDataRequest(*sbipOut, ack, destination, source, priority,"
    " addrType, broadcastType, doNotRepeat);\n"
)

SEC31_SALH_ANCHOR = "        void loop();\n"

SEC31_SALH_NEW = (
    "        void loop();\n"
    "\n"
    "        " + SEC31_MARKER + "\n"
    "        // Hands out the next sending sequence number and counts it as used.\n"
    "        uint64_t sbipTakeSequenceNumber();\n"
)

SEC31_SAL_ANCHOR = "uint64_t SecureApplicationLayer::getRandomNumber()\n"

SEC31_SAL_NEW = (
    SEC31_MARKER + "\n"
    "uint64_t SecureApplicationLayer::sbipTakeSequenceNumber()\n"
    "{\n"
    "    uint64_t seq = nextSequenceNumber(false);\n"
    "    updateSequenceNumber(false, seq + 1);\n"
    "    return seq;\n"
    "}\n"
    "\n"
    + SEC31_SAL_ANCHOR
)


def patch_security_proxy():
    done = []

    if apply_secure_edits(
        "router_object.cpp", SEC31_MARKER,
        ((SEC31_RO_ANCHOR_INC, SEC31_RO_INC), (SEC31_RO_ANCHOR, SEC31_RO_NEW)),
        "the Security Proxy properties are MISSING",
    ):
        done.append("router_object.cpp")

    if apply_secure_edits(
        "network_layer_coupler.cpp", SEC31_MARKER,
        ((SEC31_NLC_ANCHOR_DECL, SEC31_NLC_DECL), (SEC31_NLC_ANCHOR, SEC31_NLC_NEW)),
        "the Security Proxy does NOT see routed frames",
    ):
        done.append("network_layer_coupler.cpp")

    if apply_secure_edits(
        "secure_application_layer.h", SEC31_MARKER,
        ((SEC31_SALH_ANCHOR, SEC31_SALH_NEW),),
        "the Security Proxy cannot secure frames",
    ):
        done.append("secure_application_layer.h")

    if apply_secure_edits(
        "secure_application_layer.cpp", SEC31_MARKER,
        ((SEC31_SAL_ANCHOR, SEC31_SAL_NEW),),
        "the Security Proxy cannot secure frames",
    ):
        done.append("secure_application_layer.cpp")

    if done:
        print("patch_knx.py: Security Proxy applied to %s" % ", ".join(done))


patch_security_proxy()


# --------------------------------------------------------------------------
# 32. Data Secure: the SBC flag of the SCF
# --------------------------------------------------------------------------
#
# createSecureApdu() and decodeSecureApdu() turn frame().systemBroadcast()
# straight into a bool. The enum is Broadcast = 0x10 for an ordinary frame
# and SysBroadcast = 0 for a system broadcast - the wrong way round: every
# secured individual and connected frame went out with the SBC flag set.
# ETS takes such an answer as not meant for it. Seen right after the
# security mode was switched on during a secure commissioning, the first
# secured answer over the transport connection. See KNXSTACK.md 24.
#
# Set now for a frame to 0/0/0 - broadcast or system broadcast - as before
# for everything ETS already accepted (the serial number services), and no
# longer for anything addressed to a device.

SEC32_MARKER = "// sbip: SBC flag only for frames to 0/0/0, see scripts/patch_knx.py 32"

SEC32_ANCHOR_DEC = "    bool isSystemBroadcast = secureApdu.frame().systemBroadcast();\n"
SEC32_NEW_DEC = (
    "    " + SEC32_MARKER + "\n"
    "    bool isSystemBroadcast = isDstAddrGroupAddr && dstAddress == 0;\n"
)

SEC32_ANCHOR_ENC = "    bool isSystemBroadcast = plainApdu.frame().systemBroadcast();\n"
SEC32_NEW_ENC = (
    "    // sbip: see above\n"
    "    bool isSystemBroadcast = isDstAddrGroupAddr && dstAddress == 0;\n"
)


def patch_sbc_flag():
    if apply_secure_edits(
        "secure_application_layer.cpp", SEC32_MARKER,
        ((SEC32_ANCHOR_DEC, SEC32_NEW_DEC), (SEC32_ANCHOR_ENC, SEC32_NEW_ENC)),
        "secured individual frames keep the SBC flag set - ETS ignores the answers",
    ):
        print("patch_knx.py: SBC flag of secured frames fixed in secure_application_layer.cpp")


patch_sbc_flag()


# --------------------------------------------------------------------------
# 33. Tunnel addresses follow the device to its line until ETS writes them
# --------------------------------------------------------------------------
#
# At the first tunnel connection the stack fills PID_ADDITIONAL_INDIVIDUAL_-
# ADDRESSES with the device's own line, 1 to n, and stores it. A device still
# at 15.15.0 gets 15.15.1 - 15.15.10 - and keeps them after ETS has assigned
# it, say, 1.1.0. ETS then works through a tunnel on a line it does not know,
# assumes couplers between it and the device, and limits the APDU to 15
# octets: secured commissioning stops with "insufficient APDU length".
#
# On every connection: if the stored list is still exactly that filling, but
# for another line than the device's, it is filled anew for the current one.
# A list ETS wrote is never touched - tunnel addresses belong to the device's
# line anyway (03_08_03 2.5.4).

SEC33_MARKER = "// sbip: tunnel addresses follow the device, see scripts/patch_knx.py 33"

SEC33_ANCHOR = (
    "    if (propCount == KNX_TUNNELING)\n"
    "    {\n"
    "        addresses = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
)

SEC33_NEW = (
    "    " + SEC33_MARKER + "\n"
    "    // The stack's own filling for another line than the device's is stale.\n"
    "    bool sbipStale = false;\n"
    "\n"
    "    if (propCount == KNX_TUNNELING)\n"
    "    {\n"
    "        const uint8_t* stored = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
    "        bool filled = stored != nullptr;\n"
    "\n"
    "        for (int i = 0; filled && i < KNX_TUNNELING; i++)\n"
    "            filled = stored[i * 2] == stored[0] && stored[i * 2 + 1] == i + 1;\n"
    "\n"
    "        sbipStale = filled && stored[0] != _deviceObject.individualAddress() / 0x0100;\n"
    "    }\n"
    "\n"
    "    if (propCount == KNX_TUNNELING && !sbipStale)\n"
    "    {\n"
    "        addresses = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
)


def patch_tunnel_addresses_follow():
    if apply_secure_edits(
        "ip_data_link_layer.cpp", SEC33_MARKER,
        ((SEC33_ANCHOR, SEC33_NEW),),
        "tunnel addresses stay on the line the device had at its first connection",
    ):
        print("patch_knx.py: tunnel addresses follow the device in ip_data_link_layer.cpp")


patch_tunnel_addresses_follow()


# --------------------------------------------------------------------------
# 34. Extended search: the requested DIBs, and the address in DIB 5
# --------------------------------------------------------------------------
#
# ETS searches with SEARCH_REQUEST_EXTENDED and a "request DIBs" SRP, and got
# no answer at all. KnxIpSearchRequestExtended never clears requestedDIBs:
# whatever the stack frame held decided which DIBs went in, and the answer
# mostly never left. A plain search was answered, so ETS found the device -
# without the extended device information (the local APDU length) and
# without the tunnelling slots. The bound check let code 9 write one past
# the array as well.
#
# DIB 5 wrote the device's own address with pushInt, four octets: two zero
# octets went in as the address and the address itself was overwritten by
# the first additional one.

SEC34_MARKER = "// sbip: requested DIBs start cleared, see scripts/patch_knx.py 34"

SEC34_HEADER_ANCHOR = "        bool requestedDIBs[REQUESTED_DIBS_MAX]; //for now only 1 to 8\n"

SEC34_HEADER_NEW = (
    "        " + SEC34_MARKER + "\n"
    "        bool requestedDIBs[REQUESTED_DIBS_MAX + 1] = {};\n"
)

SEC34_DIB5_MARKER = "// sbip: two octets, see scripts/patch_knx.py 34"

SEC34_DIB5_ANCHOR = "    pushInt(addr, _data + 2);\n"

SEC34_DIB5_NEW = (
    "    " + SEC34_DIB5_MARKER + "\n"
    "    pushWord(addr, _data + 2);\n"
)


def patch_search_extended():
    if apply_secure_edits(
        "knx_ip_search_request_extended.h", SEC34_MARKER,
        ((SEC34_HEADER_ANCHOR, SEC34_HEADER_NEW),),
        "extended search answers depend on uninitialised memory",
    ):
        print("patch_knx.py: requested DIBs cleared in knx_ip_search_request_extended.h")

    if apply_secure_edits(
        "knx_ip_knx_addresses_dib.cpp", SEC34_DIB5_MARKER,
        ((SEC34_DIB5_ANCHOR, SEC34_DIB5_NEW),),
        "DIB 5 carries 0.0.0 as the device address",
    ):
        print("patch_knx.py: DIB 5 address fixed in knx_ip_knx_addresses_dib.cpp")


patch_search_extended()


# --------------------------------------------------------------------------
# 35. Extended function property services on a property that is not there
# --------------------------------------------------------------------------
#
# A_FunctionPropertyExtCommand and ..._StateRead look the property up and call
# Type() on whatever comes back - a property the object does not have is a
# null pointer, and the device restarts (LoadProhibited at address 0xc). ETS
# found that with the load state control of the proxy's second router object.
# Such a request is now answered with a generic error, as for a missing object.

SEC35_MARKER = "// sbip: a missing property is an error answer, see scripts/patch_knx.py 35"

SEC35_ANCHOR = (
    "    InterfaceObject* obj = getInterfaceObject(objectType, objectInstance);\n"
    "\n"
    "    if (obj)\n"
    "    {\n"
    "        PropertyDataType propType = obj->property((PropertyID)propertyId)->Type();\n"
)

SEC35_NEW = (
    "    InterfaceObject* obj = getInterfaceObject(objectType, objectInstance);\n"
    "\n"
    "    " + SEC35_MARKER + "\n"
    "    if (obj != nullptr && obj->property((PropertyID)propertyId) == nullptr)\n"
    "        obj = nullptr;\n"
    "\n"
    "    if (obj)\n"
    "    {\n"
    "        PropertyDataType propType = obj->property((PropertyID)propertyId)->Type();\n"
)


def patch_function_property_null():
    path = knx_source("bau_systemB.cpp")
    if not os.path.isfile(path):
        return

    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()

    if SEC35_MARKER in source:
        return

    if source.count(SEC35_ANCHOR) != 2:
        sys.stderr.write(
            "patch_knx.py: anchor not found twice in bau_systemB.cpp, "
            "extended function property services crash on a missing property\n"
        )
        return

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(source.replace(SEC35_ANCHOR, SEC35_NEW))

    print("patch_knx.py: missing property guarded in bau_systemB.cpp")


patch_function_property_null()


# --------------------------------------------------------------------------
# 36. Tunnel addresses from the top of the line, without the device's own
# --------------------------------------------------------------------------
#
# Until ETS writes PID_ADDITIONAL_INDIVIDUAL_ADDRESSES the stack fills it
# with the device's line, 1 to n. A device that got x.y.1 by serial number
# then had its own address as the first tunnel's, and the low numbers are
# the ones a line gives its first devices anyway. The list now comes from
# sbipDefaultTunnelAddresses() in src/knx_link.cpp: x.y.255 downwards, the
# device's own address left out, as ETS and sb-projekt hand them out.
# sbipTunnelAddressesStale() replaces the check of patch 33 and also
# recognises a list of the old form that holds the device's address.

SEC36_MARKER = "// sbip: tunnel addresses from the top of the line, see scripts/patch_knx.py 36"

SEC36_ANCHOR_DECL = '#include "ip_data_link_layer.h"\n'

SEC36_DECL = (
    SEC36_ANCHOR_DECL
    + "\n"
    + SEC36_MARKER + "\n"
    "// Defined in src/knx_link.cpp.\n"
    "void sbipDefaultTunnelAddresses(uint16_t own, uint8_t* list);\n"
    "bool sbipTunnelAddressesStale(uint16_t own, const uint8_t* list);\n"
)

SEC36_ANCHOR_STALE = (
    "        const uint8_t* stored = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
    "        bool filled = stored != nullptr;\n"
    "\n"
    "        for (int i = 0; filled && i < KNX_TUNNELING; i++)\n"
    "            filled = stored[i * 2] == stored[0] && stored[i * 2 + 1] == i + 1;\n"
    "\n"
    "        sbipStale = filled && stored[0] != _deviceObject.individualAddress() / 0x0100;\n"
)

SEC36_STALE = (
    "        const uint8_t* stored = _ipParameters.propertyData(PID_ADDITIONAL_INDIVIDUAL_ADDRESSES);\n"
    "        sbipStale = stored != nullptr && sbipTunnelAddressesStale(_deviceObject.individualAddress(), stored);\n"
)

SEC36_ANCHOR_FILL = (
    "        for (int i = 0; i < KNX_TUNNELING; i++)\n"
    "        {\n"
    "            addrbuffer[i * 2 + 1] = i + 1;\n"
    "            addrbuffer[i * 2] = _deviceObject.individualAddress() / 0x0100;\n"
    "        }\n"
)

SEC36_FILL = (
    "        sbipDefaultTunnelAddresses(_deviceObject.individualAddress(), addrbuffer);\n"
)


def patch_tunnel_addresses_top():
    if apply_secure_edits(
        "ip_data_link_layer.cpp", SEC36_MARKER,
        ((SEC36_ANCHOR_DECL, SEC36_DECL), (SEC36_ANCHOR_STALE, SEC36_STALE),
         (SEC36_ANCHOR_FILL, SEC36_FILL)),
        "tunnel addresses start at x.y.1 and may hold the device's own address",
    ):
        print("patch_knx.py: tunnel addresses from the top of the line in ip_data_link_layer.cpp")


patch_tunnel_addresses_top()


# --------------------------------------------------------------------------
# 37. Say why Data Secure dropped a telegram
# --------------------------------------------------------------------------
#
# SecureApplicationLayer::decrypt() drops a telegram without a key, a replay,
# a sync.req for another serial number or one too soon after the last
# sync.res, a sync.res nobody asked for, and a wrong MAC - silently, as the
# specification wants it on the bus, and its prints are compiled out (patch
# 22). A tool that computed the tool access MAC with sender 0.0.0 while the
# device checked it with its tunnel address cost hours that way. Each case now
# goes to sbipSecureRejectHook (src/knx_secure_diag.cpp), which counts it and
# logs it. A broadcast sync.req for another device is no failure and stays
# silent.

SEC37_MARKER = "// sbip: Data Secure drops are reported, see scripts/patch_knx.py 37"

SEC37_EDITS = (
    (
        "extern uint64_t (*sbipSequenceHook)(uint8_t counter, uint64_t value, bool store);\n",
        "extern uint64_t (*sbipSequenceHook)(uint8_t counter, uint64_t value, bool store);\n"
        + SEC37_MARKER + "\n"
        "// Reasons: 1 no key, 2 replay, 3 serial number, 4 sync.req too soon,\n"
        "// 5 no pending sync.req, 6 MAC. Defined in src/knx_secure_diag.cpp.\n"
        "extern void (*sbipSecureRejectHook)(uint8_t reason, uint16_t src, uint16_t dst, bool group,\n"
        "                                    uint8_t scf, uint64_t seq, uint64_t expected);\n"
        "#define SBIP_REJECT(reason, seq, expected) \\\n"
        "    do { if (sbipSecureRejectHook) sbipSecureRejectHook(reason, srcAddr, dstAddr, dstAddrIsGroupAddr, scf, seq, expected); } while (0)\n",
    ),
    (
        "        println(toolAccess ? \"true\" : \"false\");\n"
        "        return false;\n"
        "    }\n"
        "\n"
        "    uint8_t seqNum[6];\n"
        "    pBuf = popByteArray(seqNum, 6, pBuf);\n",
        "        println(toolAccess ? \"true\" : \"false\");\n"
        "        SBIP_REJECT(1, 0, 0);\n"
        "        return false;\n"
        "    }\n"
        "\n"
        "    uint8_t seqNum[6];\n"
        "    pBuf = popByteArray(seqNum, 6, pBuf);\n",
    ),
    (
        "                print(expectedSeqNumber, HEX);\n"
        "                return false;\n",
        "                print(expectedSeqNumber, HEX);\n"
        "                SBIP_REJECT(2, receivedSeqNumber, expectedSeqNumber);\n"
        "                return false;\n",
    ),
    (
        "                           : dstAddrIsGroupAddr || dstAddr != _deviceObj.individualAddress() || !(ourSerial || noSerial)))\n"
        "                return false;\n",
        "                           : dstAddrIsGroupAddr || dstAddr != _deviceObj.individualAddress() || !(ourSerial || noSerial)))\n"
        "            {\n"
        "                if (!dstAddrIsGroupAddr && dstAddr == _deviceObj.individualAddress())\n"
        "                    SBIP_REJECT(3, 0, 0);\n"
        "                return false;\n"
        "            }\n",
    ),
    (
        "        if ((millis() - _lastSyncRes) < 1000)\n"
        "        {\n"
        "            return false;\n"
        "        }\n",
        "        if ((millis() - _lastSyncRes) < 1000)\n"
        "        {\n"
        "            SBIP_REJECT(4, 0, 0);\n"
        "            return false;\n"
        "        }\n",
    ),
    (
        "            println(\"Cannot find matching challenge for source address!\");\n"
        "            return false;\n",
        "            println(\"Cannot find matching challenge for source address!\");\n"
        "            SBIP_REJECT(5, 0, 0);\n"
        "            return false;\n",
    ),
    (
        "            print(\" != received MAC: \");\n"
        "            print(mac, HEX);\n"
        "            println(\"\\n\");\n"
        "\n"
        "            return false;\n",
        "            print(\" != received MAC: \");\n"
        "            print(mac, HEX);\n"
        "            println(\"\\n\");\n"
        "\n"
        "            SBIP_REJECT(6, 0, 0);\n"
        "            return false;\n",
    ),
    (
        "            print(\" != decrypted MAC: \");\n"
        "            print(decryptedMac, HEX);\n"
        "            println(\"\\n\");\n"
        "\n"
        "            return false;\n",
        "            print(\" != decrypted MAC: \");\n"
        "            print(decryptedMac, HEX);\n"
        "            println(\"\\n\");\n"
        "\n"
        "            SBIP_REJECT(6, 0, 0);\n"
        "            return false;\n",
    ),
)


def patch_secure_reject_report():
    if apply_secure_edits(
        "secure_application_layer.cpp", SEC37_MARKER, SEC37_EDITS,
        "Data Secure drops telegrams without a trace",
    ):
        print("patch_knx.py: Data Secure drops reported in secure_application_layer.cpp")


patch_secure_reject_report()


# --------------------------------------------------------------------------
# 38. A coupler at x.y.z is still the coupler of line x.y
# --------------------------------------------------------------------------
#
# evaluateCouplerType() only knows x.y.0 and x.0.0; for any other address its
# else branch is commented out upstream and _couplerType keeps whatever it
# held. routeDataIndividual() then drops every frame the device itself sends
# to an individual address ("unknown coupler type"): requests to the device
# still arrive, but no answer and no T_ACK leaves, and the address can only
# be corrected by serial number. It is also evaluated once, in the
# constructor, before the address is loaded, and _currentAddress is never
# updated, so a new address is only seen by isRoutedIndividualAddress().
#
# Now x.y.z counts as the coupler of line x.y (x.0.z of area x), the address
# is remembered, and the local path re-evaluates it as well. src/knx_link.cpp
# still warns, ETS expects a coupler at x.y.0.

SEC38_MARKER = "// sbip: a coupler at x.y.z serves line x.y, see scripts/patch_knx.py 38"

SEC38_EDITS = (
    (
        "void NetworkLayerCoupler::evaluateCouplerType()\n"
        "{\n",
        "void NetworkLayerCoupler::evaluateCouplerType()\n"
        "{\n"
        "    " + SEC38_MARKER + "\n"
        "    _currentAddress = _deviceObj.individualAddress();\n"
        "\n",
    ),
    (
        "    else\n"
        "    {\n"
        "        // Device is not a router, check if TP1 bridge or TP1 repeater\n",
        "    else\n"
        "    {\n"
        "        // sbip: not a coupler address, but still the device's line - the\n"
        "        // answers of its own management have to leave somewhere.\n"
        "        _couplerType = (_deviceObj.individualAddress() & 0x0F00) == 0x0 ? BackboneCoupler : LineCoupler;\n"
        "\n"
        "        // Device is not a router, check if TP1 bridge or TP1 repeater\n",
    ),
    (
        "    // Local to main or sub line\n"
        "    if (srcIfIndex == kLocalIfIndex)\n"
        "    {\n",
        "    // Local to main or sub line\n"
        "    if (srcIfIndex == kLocalIfIndex)\n"
        "    {\n"
        "        // sbip: the address may have changed since, see patch 38\n"
        "        if (_currentAddress != _deviceObj.individualAddress())\n"
        "            evaluateCouplerType();\n"
        "\n",
    ),
)


def patch_coupler_any_address():
    if apply_secure_edits(
        "network_layer_coupler.cpp", SEC38_MARKER, SEC38_EDITS,
        "a device at x.y.z sends no answer to an individual address",
    ):
        print("patch_knx.py: coupler type for any address in network_layer_coupler.cpp")


patch_coupler_any_address()


# --------------------------------------------------------------------------
# 39. Every L_Data.con the data link layer gets, to the firmware
# --------------------------------------------------------------------------
#
# The bus monitor sees frames, not confirmations, so whether the TP-UART got
# a frame out stays invisible - and for a frame the router sends itself no
# tunnel client gets the confirmation either. sbipConfirmHook, defined in
# src/knx_link.cpp, counts them for /api/status and logs the negative ones.
# Unset it costs a pointer compare.

SEC39_MARKER = "// sbip: confirmation hook, see scripts/patch_knx.py 39"

SEC39_EDITS = (
    (
        "void DataLinkLayer::dataConReceived(CemiFrame& frame, bool success)\n"
        "{\n",
        SEC39_MARKER + "\n"
        "extern void (*sbipConfirmHook)(DptMedium medium, bool success, CemiFrame& frame);\n"
        "\n"
        "void DataLinkLayer::dataConReceived(CemiFrame& frame, bool success)\n"
        "{\n"
        "    if (sbipConfirmHook != nullptr)\n"
        "        sbipConfirmHook(mediumType(), success, frame);\n"
        "\n",
    ),
)


def patch_confirm_hook():
    if apply_secure_edits(
        "data_link_layer.cpp", SEC39_MARKER, SEC39_EDITS,
        "TP confirmations are not counted",
    ):
        print("patch_knx.py: confirmation hook in data_link_layer.cpp")


patch_confirm_hook()


# --------------------------------------------------------------------------
# 40. No TP frame of 263 octets into the stack
# --------------------------------------------------------------------------
#
# TP carries an APDU of up to 254, a frame of 263 octets, and the TP-UART 2
# emulator passes such a frame on since 0.14. The stack does not handle it:
# NPDU::length() (APDU + 2, as uint8_t) wraps to 0, and the CemiFrame copy
# constructor copies 264 octets into a buffer of 0xFF + 8. Such a frame is
# taken as invalid instead; the router itself sends at most 262 octets, see
# TP_MAX_APDU in src/knx_link.cpp.

SEC40_MARKER = "// sbip: no frame of MAX_KNX_TELEGRAM_SIZE, see scripts/patch_knx.py 40"

SEC40_EDITS = (
    (
        "    // Is the frame complete and valid\n"
        "    if (_rxFrame->isValid())\n",
        "    // Is the frame complete and valid\n"
        "    " + SEC40_MARKER + "\n"
        "    if (_rxFrame->isValid() && _rxFrame->size() < MAX_KNX_TELEGRAM_SIZE)\n",
    ),
)


def patch_longest_frame():
    if apply_secure_edits(
        "tpuart_data_link_layer.cpp", SEC40_MARKER, SEC40_EDITS,
        "a TP frame of 263 octets overruns the stack's buffers",
    ):
        print("patch_knx.py: TP frames of 263 octets dropped in tpuart_data_link_layer.cpp")


patch_longest_frame()


# --------------------------------------------------------------------------
# 41. Memory services only inside the KNX memory
# --------------------------------------------------------------------------
#
# Address and number of octets of the memory services go into a memcpy() on
# the EEPROM buffer of KNX_FLASH_SIZE octets as they arrive. A write to 4000h
# lands in the heap behind it, a read gives foreign memory away, and without
# KNX Secure anyone on the bus can do both. src/knx_memory_guard.cpp checks
# them now, after the access policies.
#
# What it refuses goes on with a number of 0: the stack then writes nothing
# and answers a read, or a write in verify mode, with number 0 and no data,
# which is what 3/3/7 3.5 and 3.6 ask for. The extended services answer with
# a return code of their own.

SEC41_MARKER = "// sbip: memory services stay inside the memory, see scripts/patch_knx.py 41"

SEC41_EDITS = (
    (
        "void ApplicationLayer::individualIndication(HopCountType hopType, Priority priority,"
        " uint16_t tsap, APDU& apdu, const SecurityControl& secCtrl)\n"
        "{\n",
        SEC41_MARKER + "\n"
        "// Defined in src/knx_memory_guard.cpp; 0 or a return code.\n"
        "uint8_t sbipMemoryCheck(uint16_t apduType, const uint8_t* data, uint16_t length, uint32_t memorySize);\n"
        "\n"
        "void ApplicationLayer::individualIndication(HopCountType hopType, Priority priority,"
        " uint16_t tsap, APDU& apdu, const SecurityControl& secCtrl)\n"
        "{\n",
    ),
    (
        "        sbipAccessDenied(*this, hopType, priority, tsap, apdu, secCtrl, sbipVerdict);\n"
        "        return;\n"
        "    }\n",
        "        sbipAccessDenied(*this, hopType, priority, tsap, apdu, secCtrl, sbipVerdict);\n"
        "        return;\n"
        "    }\n"
        "\n"
        "    uint8_t sbipMemory = sbipMemoryCheck(apdu.type(), data, apdu.length(), KNX_FLASH_SIZE);\n"
        "\n"
        "    if (sbipMemory != 0)\n"
        "    {\n"
        "        uint32_t address = ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 8) | data[4];\n"
        "\n"
        "        switch (apdu.type())\n"
        "        {\n"
        "            case MemoryExtRead:\n"
        "                memoryExtReadResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
        "                                      (ReturnCodes)sbipMemory, 0, address, data);\n"
        "                return;\n"
        "\n"
        "            case MemoryExtWrite:\n"
        "                memoryExtWriteResponse(AckRequested, priority, hopType, tsap, secCtrl,\n"
        "                                       (ReturnCodes)sbipMemory, 0, address, data);\n"
        "                return;\n"
        "\n"
        "            case MemoryRead:\n"
        "            case MemoryWrite:\n"
        "                data[0] &= 0xC0;\n"
        "                break;\n"
        "\n"
        "            case UserMemoryRead:\n"
        "            case UserMemoryWrite:\n"
        "                data[1] &= 0xF0;\n"
        "                break;\n"
        "\n"
        "            default:\n"
        "                data[1] = 0;\n"
        "                break;\n"
        "        }\n"
        "    }\n",
    ),
)


def patch_memory_guard():
    if apply_secure_edits(
        "application_layer.cpp", SEC41_MARKER, SEC41_EDITS,
        "memory services reach beyond the KNX memory",
    ):
        print("patch_knx.py: memory services limited to the KNX memory in application_layer.cpp")


patch_memory_guard()
