---
order: 0
---

# Milvus 概念速查

围绕 [从 FAISS 到 Milvus：我在 RAG 项目里踩过的向量检索坑](/ai-infra/milvus) 一文整理的单点概念卡片，按主题查阅。

## 架构与组件

- [Milvus 架构图](./milvus_arch.md)
- [磁盘架构](./磁盘架构.md)
- [Segment（段）](./Segment.md)
- [Shard（分片）](./shard.md)
- [分布式 KV 存储](./分布式KV存储.md)
- [MemoryBuffer 与 QuorumBuffer](./memory-buffer-quorum-buffer.md)

## 存储与可靠性

- [对象存储 Object Storage](./object_storage.md)
- [WAL（预写日志）](./wal.md)
- [墓碑（标记删除）](./墓碑.md)
- [Raft 一致性协议](./Raft.md)
- [Woodpecker](./woodpecker.md)

## 周边概念

- [FAISS](./faiss.md)
- [etcd](./etcd.md)
- [RPC（远程过程调用）](./RPC.md)
- [RTT（往返时延）](./RTT.md)
- [云原生](./云原生.md)
- [CNCF](./CNCF.md)
- [DevOps](./DevOps.md)
