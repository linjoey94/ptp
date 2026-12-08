// Tiny traffic-control drop observation test; no constellation or TCP flow run.
#include "network-event-logger.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/net-device-queue-interface.h"
#include "ns3/point-to-point-module.h"
#include "ns3/traffic-control-module.h"

using namespace ns3;
uint32_t oldTraceCount = 0, preciseTraceCount = 0;
Ptr<NetDevice> expectedDevice;

void OldDrop(Ptr<const Packet>) { ++oldTraceCount; }
void PreciseDrop(Ptr<const Packet>, Ptr<const NetDevice> device) {
    NS_ABORT_MSG_IF(device != expectedDevice, "Trace used a different device");
    ++preciseTraceCount;
}

int main(int argc, char** argv) {
    NS_ABORT_MSG_IF(argc != 2, "Expected temporary log directory");
    NodeContainer nodes;
    nodes.Create(2);
    PointToPointHelper p2p;
    auto devices = p2p.Install(nodes);
    InternetStackHelper internet;
    internet.Install(nodes);
    Ipv4AddressHelper addresses;
    addresses.SetBase("10.0.0.0", "255.255.255.0");
    auto ips = addresses.Assign(devices);
    TrafficControlHelper trafficControl;
    trafficControl.Uninstall(devices);
    expectedDevice = devices.Get(0);
    auto layer = nodes.Get(0)->GetObject<TrafficControlLayer>();
    layer->TraceConnectWithoutContext("TcDrop", MakeCallback(&OldDrop));
    layer->TraceConnectWithoutContext("TcDeviceDrop", MakeCallback(&PreciseDrop));
    {
        NetworkEventLogger logger(nodes, argv[1], true, false);
        Simulator::Schedule(MilliSeconds(1), [layer, ips] {
            auto queues = expectedDevice->GetObject<NetDeviceQueueInterface>();
            NS_ABORT_MSG_IF(!queues, "No device queue interface");
            queues->GetTxQueue(0)->Stop();
            auto packet = Create<Packet>(100);
            TcpHeader tcp;
            tcp.SetSourcePort(4000); tcp.SetDestinationPort(1024);
            tcp.SetFlags(TcpHeader::ACK);
            packet->AddHeader(tcp);
            Ipv4Header ip;
            ip.SetSource(ips.GetAddress(0)); ip.SetDestination(ips.GetAddress(1));
            ip.SetProtocol(6); ip.SetPayloadSize(packet->GetSize()); ip.SetTtl(64);
            auto item = Create<Ipv4QueueDiscItem>(packet, expectedDevice->GetBroadcast(), 0x0800, ip);
            layer->Send(expectedDevice, item);
        });
        Simulator::Stop(MilliSeconds(2));
        Simulator::Run();
        NS_ABORT_MSG_IF(oldTraceCount != 1 || preciseTraceCount != 1, "Missing or duplicated drop traces");
    }
    Simulator::Destroy();
}
