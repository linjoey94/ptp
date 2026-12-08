// Tiny real-ns-3 queue test: no satellites, TCP applications or experiment runs.
#include "queue-sample-logger.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/point-to-point-module.h"

using namespace ns3;

int main(int argc, char** argv) {
    NS_ABORT_MSG_IF(argc != 2, "Expected temporary output directory");
    NodeContainer nodes;
    nodes.Create(3);
    PointToPointHelper helper;
    helper.SetQueue("ns3::DropTailQueue<Packet>", "MaxSize", StringValue("1p"));
    auto left = helper.Install(nodes.Get(0), nodes.Get(1));
    auto right = helper.Install(nodes.Get(1), nodes.Get(2));
    InternetStackHelper internet;
    internet.Install(nodes);
    Ipv4AddressHelper addresses;
    addresses.SetBase("10.0.0.0", "255.255.255.0");
    addresses.Assign(left);
    addresses.NewNetwork();
    addresses.Assign(right);
    auto queue = DynamicCast<PointToPointNetDevice>(left.Get(0))->GetQueue();
    QueueSampleLogger logger(nodes, argv[1], true, 10000000, 40000000);
    Simulator::Schedule(MilliSeconds(1), [queue] {
        NS_ABORT_MSG_IF(!queue->Enqueue(Create<Packet>(100)), "Initial enqueue failed");
    });
    Simulator::Schedule(MilliSeconds(3), [queue] {
        NS_ABORT_MSG_IF(queue->Enqueue(Create<Packet>(100)), "Full queue should reject");
    });
    Simulator::Schedule(MilliSeconds(12), [queue] { queue->Dequeue(); });
    Simulator::Schedule(MilliSeconds(13), [queue] { queue->Enqueue(Create<Packet>(100)); });
    Simulator::Schedule(MilliSeconds(22), [queue] { queue->Remove(); });
    Simulator::Stop(MilliSeconds(40));
    Simulator::Run();
    logger.Finalize();
    Simulator::Destroy();
}
