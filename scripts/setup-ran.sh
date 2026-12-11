#!/bin/bash
set -ex
export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y build-essential cmake git pkg-config libfftw3-dev libmbedtls-dev \
  libsctp-dev libyaml-cpp-dev libgtest-dev libzmq3-dev libboost-program-options-dev \
  libconfig++-dev gnuradio python3-pip python3-yaml

# Python deps for the SON-RL allocator and its LLM orchestrator. The allocator
# falls back to an offline simulated-LLM if the SDK/key/network are absent, so
# this install is only needed to drive the real model (allocator/llm_orchestrator.py).
pip3 install --no-input anthropic || echo "WARN: anthropic SDK not installed; LLM orchestrator will run offline only"

# numpy backs the SON-RL tabular Q-agent (allocator/son_rl/): the complete
# SON + Q-learning + reward-orchestrator controller and its hardware backend.
pip3 install --no-input numpy || echo "WARN: numpy not installed; son_rl controller will not load the Q-table"

cd /opt

# srsRAN Project (gNB)
git clone --depth 1 -b release_24_10_1 https://github.com/srsran/srsRAN_Project.git
cd srsRAN_Project && mkdir build && cd build
cmake .. -DENABLE_ZEROMQ=ON -DENABLE_EXPORT=ON
make -j"$(nproc)" gnb
cd /opt

# srsRAN 4G (srsUE)
git clone --depth 1 https://github.com/srsran/srsRAN_4G.git
cd srsRAN_4G && mkdir build && cd build
cmake .. -DENABLE_ZEROMQ=ON
make -j"$(nproc)" srsue

# Network namespaces for the 6 service UEs + the attacker UE (ue7)
for i in 1 2 3 4 5 6 7; do ip netns add ue$i || true; done

echo "RAN SETUP DONE"
