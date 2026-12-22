#!/bin/bash
# Linux, root: два «компьютера» в одной сети, у каждого включён VPN, который забирает весь трафик, даже домашний.
# bash tests/test_vpn.sh <папка с clipsync.py>
SRC=${1:-.}; HERE=$(cd "$(dirname "$0")" && pwd); T=$(mktemp -d)
ip netns add csA; ip netns add csB
trap 'ip netns del csA; ip netns del csB' EXIT
ip link add ethA netns csA type veth peer name ethB netns csB
for n in A:1:2 B:2:1; do IFS=: read x me other <<<"$n"
  N="ip -n cs$x"
  $N link set lo up; $N addr add 192.168.50.$me/24 brd + dev eth$x; $N link set eth$x up
  $N link add tun0 type veth peer name tunp; $N link set tunp up; $N addr add 172.19.0.1/30 dev tun0; $N link set tun0 up
  $N route add default dev eth$x
  if [ -z "$NOVPN" ]; then
    $N route add 0.0.0.0/1 dev tun0; $N route add 128.0.0.0/1 dev tun0
    $N route add 255.255.255.255/32 dev tun0; $N route add 192.168.50.$other/32 dev tun0
  fi
done
CODE=TEST-2345
ip netns exec csA python3 "$HERE/vpn_node.py" "$SRC" A $CODE $T/a & ip netns exec csB python3 "$HERE/vpn_node.py" "$SRC" B $CODE $T/b | tee $T/out; wait
grep -q "сквозь VPN" $T/out && echo "VPN ОК" || { echo "НЕТ СВЯЗИ"; exit 1; }
