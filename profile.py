"""5G testbed with network slicing: Open5GS core + srsRAN gNB + 7 srsUEs (ZMQ simulated RF).

Instructions:
Wait for the startup scripts to finish (check /local/setup.log on each node).
Then on the 'ran' node, start the gNB, then the UEs, then the broker LAST:

    sudo /opt/srsRAN_Project/build/apps/gnb/gnb -c /local/repository/config/gnb.yaml
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue1.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue2.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue3.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue4.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue5.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue6.conf
    sudo /opt/srsRAN_4G/build/srsue/src/srsue /local/repository/config/slices/ue7.conf   # attacker; optional
    python3 /local/repository/scripts/zmq-broker.py

Slices: UE1 eMBB 10.45 / UE2 URLLC 10.46 / UE3 mMTC 10.47 /
        UE4 V2X 10.48 / UE5 Video 10.49 / UE6 IoT2 10.50 /
        UE7 ATK 10.51 (adversary-controlled; only needed for the allocator attack,
        allocator/allocator_attack.py -- the other experiments ignore it).
"""

import geni.portal as portal
import geni.rspec.pg as rspec

pc = portal.Context()
pc.defineParameter("nodetype", "Hardware type", portal.ParameterType.NODETYPE, "d740")
params = pc.bindParameters()
request = pc.makeRequestRSpec()

IMAGE = "urn:publicid:IDN+emulab.net+image+emulab-ops//UBUNTU22-64-STD"

lan = request.LAN("lan")

# 5G core node
cn = request.RawPC("cn")
cn.hardware_type = params.nodetype
cn.disk_image = IMAGE
cn_if = cn.addInterface("if0")
cn_if.addAddress(rspec.IPv4Address("10.10.1.1", "255.255.255.0"))
lan.addInterface(cn_if)
cn.addService(rspec.Execute(shell="bash",
    command="sudo bash /local/repository/scripts/setup-cn.sh > /local/setup.log 2>&1"))

# RAN node (gNB + 6 UEs + ZMQ broker)
ran = request.RawPC("ran")
ran.hardware_type = params.nodetype
ran.disk_image = IMAGE
ran_if = ran.addInterface("if0")
ran_if.addAddress(rspec.IPv4Address("10.10.1.2", "255.255.255.0"))
lan.addInterface(ran_if)
ran.addService(rspec.Execute(shell="bash",
    command="sudo bash /local/repository/scripts/setup-ran.sh > /local/setup.log 2>&1"))

pc.printRequestRSpec(request)
