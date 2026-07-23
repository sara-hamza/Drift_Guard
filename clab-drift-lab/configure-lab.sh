#!/usr/bin/env bash
# Configure the drift-lab SR Linux nodes to the intended point-to-point design.
#
# This is Phase-1 (lab) setup, not platform code: the drift platform itself is
# read-only end to end and never writes to a device. It exists so the lab has real
# data-plane state for the parser-engine and drift-engine to work against.
#
# Intended design (mirrors the links in ../topology.clab.yml):
#
#   r1:e1-1 <-> r2:e1-1   10.0.12.0/30
#   r2:e1-2 <-> r3:e1-1   10.0.23.0/30
#   r3:e1-2 <-> r1:e1-2   10.0.13.0/30
#
# Idempotent: re-running simply re-applies the same values.
set -euo pipefail

configure() {
  local node="$1" if1="$2" ip1="$3" desc1="$4" if2="$5" ip2="$6" desc2="$7"
  echo "--- configuring ${node} ---"
  docker exec -i "clab-drift-lab-${node}" sr_cli -d << EOF
enter candidate
# Containerlab sets the hostname operationally but leaves it out of the running
# datastore, so a config-based parser sees no hostname at all. Set it explicitly.
set / system name host-name ${node}
set / interface ${if1} admin-state enable
set / interface ${if1} description "${desc1}"
set / interface ${if1} subinterface 0 admin-state enable
set / interface ${if1} subinterface 0 ipv4 admin-state enable
set / interface ${if1} subinterface 0 ipv4 address ${ip1}
set / interface ${if2} admin-state enable
set / interface ${if2} description "${desc2}"
set / interface ${if2} subinterface 0 admin-state enable
set / interface ${if2} subinterface 0 ipv4 admin-state enable
set / interface ${if2} subinterface 0 ipv4 address ${ip2}
set / network-instance default type default
set / network-instance default admin-state enable
set / network-instance default interface ${if1}.0
set / network-instance default interface ${if2}.0
commit save
EOF
}

configure r1 ethernet-1/1 10.0.12.1/30 to-r2 ethernet-1/2 10.0.13.2/30 to-r3
configure r2 ethernet-1/1 10.0.12.2/30 to-r1 ethernet-1/2 10.0.23.1/30 to-r3
configure r3 ethernet-1/1 10.0.23.2/30 to-r2 ethernet-1/2 10.0.13.1/30 to-r1

echo "--- done ---"
