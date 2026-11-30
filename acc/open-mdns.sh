#!/usr/bin/env bash
# Acceptance environment: the sandbox's NixOS firewall drops mDNS (UDP 5353) on the network
# interface, so Home Assistant cannot discover the simulated HomeKit thermostat. Allow it,
# through a privileged container (no sudo here). Not persistent: run again after a VM restart.
set -euo pipefail
NFT="$(nix build nixpkgs#nftables --no-link --print-out-paths | tail -1)/bin/nft"
nft() { docker run --rm --privileged --network host -v /nix:/nix ubuntu:26.04 "$NFT" "$@" 2> >(grep -v '^# Warning' >&2); }
for fam in ip ip6; do
    chain="$(nft list chain "$fam" filter nixos-fw)"
    grep -q 'udp dport 5353 accept' <<<"$chain" ||
        nft insert rule "$fam" filter nixos-fw udp dport 5353 accept
done
echo "[acc] mDNS (UDP 5353) allowed"
