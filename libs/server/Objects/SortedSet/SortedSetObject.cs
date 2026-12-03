// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

using System;
using System.Buffers.Text;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using Garnet.common;
using Tsavorite.core;

namespace Garnet.server
{
#pragma warning disable CS1591 // Missing XML comment for publicly visible type or member

    /// <summary>
    /// Operations on SortedSet.
    /// Persisted in the AOF via RespInputHeader.SubId, so values are EXPLICIT and APPEND-ONLY:
    /// never change/reorder an existing value; add new operations at the end with the next value.
    /// </summary>
    public enum SortedSetOperation : byte
    {
        ZADD = 0,
        ZCARD = 1,
        ZPOPMAX = 2,
        ZSCORE = 3,
        ZREM = 4,
        ZCOUNT = 5,
        ZINCRBY = 6,
        ZRANK = 7,
        ZRANGE = 8,
        GEOADD = 9,
        GEOHASH = 10,
        GEODIST = 11,
        GEOPOS = 12,
        GEOSEARCH = 13,
        ZREVRANK = 14,
        ZREMRANGEBYLEX = 15,
        ZREMRANGEBYRANK = 16,
        ZREMRANGEBYSCORE = 17,
        ZLEXCOUNT = 18,
        ZPOPMIN = 19,
        ZRANDMEMBER = 20,
        ZDIFF = 21,
        ZSCAN = 22,
        ZMSCORE = 23,
        ZEXPIRE = 24,
        ZTTL = 25,
        ZPERSIST = 26,
        ZCOLLECT = 27,
    }

    /// <summary>
    /// Options for specifying the range in sorted set operations.
    /// </summary>
    [Flags]
    public enum SortedSetRangeOpts : byte
    {
        /// <summary>
        /// No options specified.
        /// </summary>
        None = 0,
        /// <summary>
        /// Range by score.
        /// </summary>
        ByScore = 1,
        /// <summary>
        /// Range by lexicographical order.
        /// </summary>
        ByLex = 1 << 1,
        /// <summary>
        /// Reverse the range order.
        /// </summary>
        Reverse = 1 << 2,
        /// <summary>
        /// Store the result.
        /// </summary>
        Store = 1 << 3,
        /// <summary>
        /// Include scores in the result.
        /// </summary>
        WithScores = 1 << 4
    }

    [Flags]
    public enum SortedSetAddOption
    {
        None = 0,
        /// <summary>
        /// Only update elements that already exist. Don't add new elements.
        /// </summary>
        XX = 1,
        /// <summary>
        /// Only add new elements. Don't update already existing elements.
        /// </summary>
        NX = 1 << 1,
        /// <summary>
        /// Only update existing elements if the new score is less than the current score.
        /// </summary>
        LT = 1 << 2,
        /// <summary>
        /// Only update existing elements if the new score is greater than the current score.
        /// </summary>
        GT = 1 << 3,
        /// <summary>
        /// Modify the return value from the number of new elements added, to the total number of elements changed.
        /// Changed elements are new elements added and elements already existing for which the score was updated.
        /// </summary>
        CH = 1 << 4,
        /// <summary>
        /// When this option is specified ZADD acts like ZINCRBY. Only one score-element pair can be specified in this mode.
        /// </summary>
        INCR = 1 << 5,
    }

    /// <summary>
    /// Order variations for sorted set commands
    /// </summary>
    public enum SortedSetOrderOperation
    {
        /// <summary>
        /// Rank(by index of the elements)
        /// </summary>
        ByRank,

        /// <summary>
        /// Score ordering
        /// </summary>
        ByScore,

        /// <summary>
        /// Lexicographical ordering (relies on all elements having the same score).
        /// </summary>
        ByLex,
    }

    /// <summary>
    /// Sorted Set
    /// </summary>
    public partial class SortedSetObject : GarnetObjectBase
    {
        private readonly SortedSet<(double Score, byte[] Element)> sortedSet;
        private readonly SortedSetMemberStore sortedSetDict;

        // Expiration state for members with a TTL. Both structures are null until the first TTL is set, are allocated
        // together by InitializeExpirationStructures, and are torn back down together by
        // CleanupExpirationStructuresIfEmpty once no member has a TTL. HasExpirableItems() tests expirationTimes and
        // guards every access to either of them.

        // The expiration time, in UTC ticks, of each member that has one, and the source of truth for whether a member
        // is expired. A member absent from this dictionary never expires.
        private Dictionary<byte[], long> expirationTimes;

        // The same expirations ordered soonest-first, so lazy cleanup only has to inspect the head of the queue.
        // PriorityQueue has no update operation, so resetting a member's TTL enqueues a second entry and leaves the
        // stale one behind, and removing a member leaves its entry behind entirely. Entries are therefore only hints:
        // DeleteExpiredItemsWorker re-checks each one against expirationTimes and discards it if the member is gone or
        // now carries a different expiration.
        private PriorityQueue<byte[], long> expirationQueue;

        // Byte #31 is used to denote if key has expiration (1) or not (0)
        private const int ExpirationBitMask = 1 << 31;

        /// <summary>
        /// Constructor
        /// </summary>
        public SortedSetObject()
            : base(MemoryUtils.SortedSetOverhead + MemoryUtils.DictionaryOverhead)
        {
            sortedSet = new(SortedSetComparer.Instance);
            sortedSetDict = new SortedSetMemberStore();
        }

        /// <summary>
        /// Construct from binary serialized form
        /// </summary>
        public SortedSetObject(BinaryReader reader)
            : base(reader, MemoryUtils.SortedSetOverhead + MemoryUtils.DictionaryOverhead)
        {
            sortedSet = new(SortedSetComparer.Instance);
            sortedSetDict = new SortedSetMemberStore();

            var count = reader.ReadInt32();
            if (count == SortedSetSideStore.StubMarker)
            {
                // Delta mode stub: the members are in the side store. Take them already loaded by a recovery loader thread when
                // there is one (parallel loading), else load them here.
                var uid = reader.ReadInt64();
                var seq = reader.ReadInt64();
                var expected = reader.ReadInt32();
                var loaded = SortedSetSideStore.TryTakePrefetched(uid, seq, out var prefetched)
                    ? (LoadedMembers)prefetched
                    : LoadMembers(uid, seq);
                if (loaded.Store.Count != expected)
                    throw new GarnetException($"Sorted set side store chain of {uid:x16} at {seq} has {loaded.Store.Count} members, expected {expected}");
                sortedSetDict = loaded.Store;
                sortedSet = loaded.Tree;
                HeapMemorySize += loaded.HeapBytes;
                SortedSetSideStore.RecordRecoveryReference(uid, loaded.ChainStart);
                return;
            }
            for (var i = 0; i < count; i++)
            {
                var keyLength = reader.ReadInt32();
                var hasExpiration = (keyLength & ExpirationBitMask) != 0;
                keyLength &= ~ExpirationBitMask;
                var item = reader.ReadBytes(keyLength);
                var score = reader.ReadDouble();
                var canAddItem = true;
                long expiration = 0;

                if (hasExpiration)
                {
                    expiration = reader.ReadInt64();
                    canAddItem = expiration >= DateTimeOffset.UtcNow.Ticks;
                }

                if (canAddItem)
                {
                    sortedSetDict.Add(item, score);
                    _ = sortedSet.Add((score, item));
                    UpdateSize(item);

                    if (expiration > 0)
                    {
                        InitializeExpirationStructures();
                        expirationTimes.Add(item, expiration);
                        expirationQueue.Enqueue(item, expiration);
                        UpdateExpirationSize(add: true);
                    }
                }
            }
        }

        /// <summary>Members of a sorted set loaded from a side store chain, built into the object's structures (on any thread).</summary>
        internal sealed class LoadedMembers
        {
            public SortedSetMemberStore Store;
            public SortedSet<(double Score, byte[] Element)> Tree;
            public long HeapBytes;
            public long ChainStart;
        }

        /// <summary>Load the chain (<paramref name="uid"/>, <paramref name="seq"/>) and build the member store and the score tree from it.
        /// Touches no shared state, so recovery loader threads can run it for several sets at once.</summary>
        internal static LoadedMembers LoadMembers(long uid, long seq)
        {
            var members = SortedSetSideStore.LoadChain(uid, seq, out var chainStart);
            var loaded = new LoadedMembers
            {
                Store = new SortedSetMemberStore(),
                Tree = new SortedSet<(double Score, byte[] Element)>(SortedSetComparer.Instance),
                ChainStart = chainStart,
            };
            foreach (var (item, score) in members)
            {
                loaded.Store.Add(item, score);
                _ = loaded.Tree.Add((score, item));
                loaded.HeapBytes += ItemSize(item);
            }
            return loaded;
        }

        /// <summary>Recovery loader entry (<see cref="SortedSetSideStore.StartPrefetch"/>).</summary>
        internal static object LoadMembersForPrefetch(long uid, long seq) => LoadMembers(uid, seq);

        /// <summary>
        /// Copy constructor
        /// </summary>
        public SortedSetObject(SortedSetObject sortedSetObject)
            : base(sortedSetObject.HeapMemorySize)
        {
            sortedSet = sortedSetObject.sortedSet;
            sortedSetDict = sortedSetObject.sortedSetDict;
            expirationTimes = sortedSetObject.expirationTimes;
            expirationQueue = sortedSetObject.expirationQueue;
        }

        /// <inheritdoc />
        public override byte Type => (byte)GarnetObjectType.SortedSet;

        /// <summary>
        /// Get sorted set as a dictionary.
        /// </summary>
        public Dictionary<byte[], double> Dictionary
        {
            get
            {
                if (!HasExpirableItems() || (expirationQueue.TryPeek(out _, out var expiration) && expiration > DateTimeOffset.UtcNow.Ticks))
                {
                    // In member mode the live map is not handed out: callers get a copy, so no write can bypass the store.
                    return sortedSetDict.PlainDictionary ?? new Dictionary<byte[], double>(sortedSetDict, ByteArrayComparer.Instance);
                }

                var result = new Dictionary<byte[], double>(ByteArrayComparer.Instance);
                foreach (var kvp in sortedSetDict)
                {
                    if (!IsExpired(kvp.Key))
                    {
                        result.Add(kvp.Key, kvp.Value);
                    }
                }
                return result;
            }
        }

        /// <summary>
        /// Serialize
        /// </summary>
        /// <remarks>
        /// Serialization must not mutate the object. It runs on the flush path while readers may concurrently access
        /// the same instance, and only writers are excluded from a record that is being serialized. Expired members
        /// are therefore skipped rather than deleted; the mutating paths remove them from the live object.
        /// </remarks>
        public override void DoSerialize(BinaryWriter writer)
        {
            base.DoSerialize(writer);

            // Both passes share a single timestamp so they agree on exactly which members are expired; otherwise a
            // member could expire between them and the declared count would not match the entries written.
            var now = DateTimeOffset.UtcNow.Ticks;
            var expirations = expirationTimes;

            var count = sortedSetDict.Count;
            if (expirations is not null)
            {
                count = 0;
                foreach (var kvp in sortedSetDict)
                {
                    if (!expirations.TryGetValue(kvp.Key, out var expiration) || expiration >= now)
                        count++;
                }
            }

            writer.Write(count);
            foreach (var kvp in sortedSetDict)
            {
                if (expirations is not null && expirations.TryGetValue(kvp.Key, out var expiration))
                {
                    if (expiration < now)
                        continue;

                    writer.Write(kvp.Key.Length | ExpirationBitMask);
                    writer.Write(kvp.Key);
                    writer.Write(kvp.Value);
                    writer.Write(expiration);
                    count--;
                    continue;
                }

                writer.Write(kvp.Key.Length);
                writer.Write(kvp.Key);
                writer.Write(kvp.Value);
                count--;
            }
            Debug.Assert(count == 0);
        }

        // Research prototype (GARNET_SORTEDSET_MEMBER_CHECKPOINT=1): the snapshot view that preserves this object's (v) members
        // during a checkpoint, while a superseding clone keeps modifying the shared member store. Never copied to clones.
        private SortedSetMemberStore.View snapshotView;

        /// <inheritdoc />
        protected override bool TryOpenSnapshotView()
        {
            // Member TTLs live in structures shared with clones that the view does not preserve. If this object has none,
            // a clone that adds one allocates its own (InitializeExpirationStructures), so this object's data is unaffected.
            if (expirationTimes is not null)
                return false;
            var view = sortedSetDict.TryOpenView(this);
            if (view is null)
                return false;
            snapshotView = view;
            return true;
        }

        /// <inheritdoc />
        protected override bool WriteSnapshotView(BinaryWriter writer)
        {
            var view = snapshotView ?? throw new InvalidOperationException("No open snapshot view");
            try
            {
                // Delta mode: a large set flushed into a snapshot file goes to the side store, and the snapshot gets a stub. Anything
                // else (the main log, small sets) gets the members inline, exactly as DoSerialize writes them. So does a set that changed
                // in more than a quarter of its members since the last snapshot write: a delta would save little, and the snapshot's
                // own write path is faster than a full chain file (the next low-change checkpoint starts a new chain).
                var highChurn = view.ChangedSinceBase + view.DeletedSinceBase > SortedSetSideStore.MaxDeltaRatio * view.Count;
                if (HeapObjectBase.InSnapshotFlush && SortedSetSideStore.Enabled && view.Count >= SortedSetSideStore.MinMembers && !highChurn)
                {
                    WriteViewToSideStore(writer, view);
                    return true;
                }
                WriteViewInline(writer, view);
                return false;
            }
            finally
            {
                CloseSnapshotView();
            }
        }

        void WriteViewInline(BinaryWriter writer, SortedSetMemberStore.View view)
        {
            // Same format as DoSerialize for an object without member TTLs.
            base.DoSerialize(writer);
            writer.Write(view.Count);
            var rows = new List<(byte[] Key, double Score)>(128);
            var changed = SortedSetDeltaTrace.Enabled ? new List<bool>(128) : null;
            var written = 0;
            long fullBytes = sizeof(int), changedCount = 0, changedBytes = 0;
            while (!sortedSetDict.Done(view))
            {
                sortedSetDict.ReadInto(view, rows, changed: changed);
                for (var i = 0; i < rows.Count; i++)
                {
                    var (key, score) = rows[i];
                    writer.Write(key.Length);
                    writer.Write(key);
                    writer.Write(score);
                    if (changed is not null)
                    {
                        var rowBytes = sizeof(int) + key.Length + sizeof(double);
                        fullBytes += rowBytes;
                        if (changed[i])
                        {
                            changedCount++;
                            changedBytes += rowBytes;
                        }
                    }
                }
                written += rows.Count;
            }
            if (written != view.Count)
                throw new InvalidOperationException($"Snapshot view wrote {written} members, expected {view.Count}");
            if (changed is not null)
            {
                // Estimated delta = changed or added rows, plus deleted keys (length + key), plus two counts. No base: a full write.
                var deltaBytes = view.BaseEpoch == 0 ? fullBytes
                    : 2 * sizeof(int) + changedBytes + view.DeletedSinceBase * sizeof(int) + view.DeletedKeyBytesSinceBase;
                SortedSetDeltaTrace.Record(sortedSetDict, view.Count, changedCount, view.DeletedSinceBase, view.BaseEpoch, fullBytes, deltaBytes,
                    HeapObjectBase.InSnapshotFlush ? "inline" : "inline_mainlog", 0,
                    new SortedSetDeltaTrace.Phases(0, 0, 0, 0, 0, 0, 0, sortedSetDict.MaxWriterWaitUs));
            }

            if (!SortedSetSideStore.DeltaMode)
                sortedSetDict.CommitBase(view);  // estimate only (step 1): assume this checkpoint completes
            else if (HeapObjectBase.InSnapshotFlush)
                sortedSetDict.ResetChain(view);  // the snapshot holds this set inline; a later chain must start with a full file
        }

        void WriteViewToSideStore(BinaryWriter writer, SortedSetMemberStore.View view)
        {
            var store = sortedSetDict;
            var uid = store.Uid;
            // The base is read once, under the store's gate, together with the check that it is still the one the view was opened
            // against (deleted keys and changes since it still recorded). Everything below uses these values: a foreground write that
            // drops the base meanwhile must not change the base number written into this delta's header.
            var intact = store.TryGetBase(view, out var baseSeq, out var baseChainStart, out var chainDeltas);
            var full = !intact
                || chainDeltas >= SortedSetSideStore.MaxChainDeltas
                || view.ChangedSinceBase + view.DeletedSinceBase > SortedSetSideStore.MaxDeltaRatio * view.Count
                || !SortedSetSideStore.Exists(uid, baseSeq)
                || !SortedSetSideStore.Exists(uid, baseChainStart);
            var seq = store.AllocateSeq();  // never reuses a number: a file of the last completed checkpoint's chain may still exist
            var chainStart = full ? seq : baseChainStart;

            // Phase timing (trace only): finding the rows to write (reading the view), encoding them into the file stream, and
            // committing the file (trailer, write-out, fsync).
            var timed = SortedSetDeltaTrace.Enabled;
            long tStart = timed ? Stopwatch.GetTimestamp() : 0, scanTicks = 0, encodeTicks = 0, commitTicks = 0;
            long changedCount = 0, fileBytes, read = 0;
            double fsyncUs;
            var listRead = false;
            using (var file = SortedSetSideStore.CreateWriter(uid, seq, full, full ? 0 : baseSeq, chainStart))
            {
                if (!full)
                {
                    var deleted = new List<byte[]>(1024);
                    while (true)
                    {
                        store.ReadDeletedKeys(view, deleted);
                        if (deleted.Count == 0)
                            break;
                        foreach (var key in deleted)
                            file.Delete(key);
                    }
                }
                var rows = new List<(byte[] Key, double Score)>(128);
                // A delta reads only the members changed since the base, from the change list, unless that is off or unavailable.
                listRead = !full && SortedSetMemberStore.ListMode && store.TryBeginChangeListRead(view);
                var changed = full || listRead ? null : new List<bool>(128);
                while (true)
                {
                    var t0 = timed ? Stopwatch.GetTimestamp() : 0;
                    if (store.Done(view))
                        break;
                    if (listRead)
                        store.ReadChanged(view, rows);
                    else
                        store.ReadInto(view, rows, changed: changed);
                    var t1 = timed ? Stopwatch.GetTimestamp() : 0;
                    for (var i = 0; i < rows.Count; i++)
                    {
                        if (full || listRead || changed[i])
                        {
                            file.Upsert(rows[i].Key, rows[i].Score);
                            changedCount++;
                        }
                    }
                    read += rows.Count;
                    if (timed)
                    {
                        var t2 = Stopwatch.GetTimestamp();
                        scanTicks += t1 - t0;
                        encodeTicks += t2 - t1;
                    }
                }
                if (!listRead && read != view.Count)
                    throw new InvalidOperationException($"Snapshot view read {read} members, expected {view.Count}");
                var tc = timed ? Stopwatch.GetTimestamp() : 0;
                file.Commit();
                if (timed)
                    commitTicks = Stopwatch.GetTimestamp() - tc;
                fileBytes = file.Length;
                fsyncUs = file.FsyncUs;
            }

            // The file is on disk: it is the base for the next chain file, and this checkpoint's stub refers to its chain.
            store.CommitChainFile(view, seq, full);
            SortedSetSideStore.RecordCheckpointReference(uid, chainStart, seq);

            base.DoSerialize(writer);
            writer.Write(SortedSetSideStore.StubMarker);
            writer.Write(uid);
            writer.Write(seq);
            writer.Write(view.Count);

            if (timed)
            {
                static double Us(long ticks) => ticks * 1e6 / Stopwatch.Frequency;
                SortedSetDeltaTrace.Record(store, view.Count, changedCount, full ? 0 : view.DeletedSinceBase, view.BaseEpoch, 0, 0,
                    full ? "side_full" : listRead ? "side_delta_list" : "side_delta", fileBytes,
                    new SortedSetDeltaTrace.Phases(read, Us(scanTicks), Us(encodeTicks), Us(commitTicks), fsyncUs, Us(Stopwatch.GetTimestamp() - tStart),
                        store.LastCommitBaseHoldUs, store.MaxWriterWaitUs));
            }
        }

        /// <inheritdoc />
        protected override void CloseSnapshotView()
        {
            var view = System.Threading.Interlocked.Exchange(ref snapshotView, null);
            if (view is not null)
                sortedSetDict.Close(view);
        }

        /// <summary>
        /// Add to SortedSet
        /// </summary>
        /// <param name="item"></param>
        /// <param name="score"></param>
        public void Add(byte[] item, double score)
        {
            DeleteExpiredItems();

            sortedSetDict.Add(item, score);
            _ = sortedSet.Add((score, item));

            UpdateSize(item);
        }

        /// <summary>
        /// Check for equality
        /// </summary>
        public bool Equals(SortedSetObject other)
        {
            if (sortedSetDict.Count != other.sortedSetDict.Count)
                return false;

            foreach (var key in sortedSetDict)
            {
                if (IsExpired(key.Key) && IsExpired(key.Key))
                    continue;

                if (IsExpired(key.Key) || IsExpired(key.Key))
                    return false;

                if (!other.sortedSetDict.TryGetValue(key.Key, out var otherValue) || key.Value != otherValue)
                    return false;
            }

            return true;
        }

        /// <inheritdoc />
        public override void Dispose() { }

        /// <inheritdoc />
        public override GarnetObjectBase Clone() => new SortedSetObject(this);

        /// <inheritdoc />
        public override bool Operate(ref ObjectInput input, ref ObjectOutput output,
                                     byte respProtocolVersion)
        {
            var header = input.header;
            if (header.type != GarnetObjectType.SortedSet)
            {
                // Indicates an incorrect type of key
                output.OutputFlags |= ObjectOutputFlags.WrongType;
                output.SpanByteAndMemory.Length = 0;
                return true;
            }

            var op = header.SortedSetOp;
            switch (op)
            {
                case SortedSetOperation.ZADD:
                    SortedSetAdd(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZREM:
                    SortedSetRemove(ref input, ref output);
                    break;
                case SortedSetOperation.ZCARD:
                    SortedSetLength(ref output);
                    break;
                case SortedSetOperation.ZPOPMAX:
                    SortedSetPopMinOrMaxCount(ref input, ref output, respProtocolVersion, op);
                    break;
                case SortedSetOperation.ZSCORE:
                    SortedSetScore(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZMSCORE:
                    SortedSetScores(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZCOUNT:
                    SortedSetCount(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZINCRBY:
                    SortedSetIncrement(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZRANK:
                    SortedSetRank(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZEXPIRE:
                    SortedSetExpire(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZTTL:
                    SortedSetTimeToLive(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZPERSIST:
                    SortedSetPersist(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZCOLLECT:
                    SortedSetCollect(ref input, ref output);
                    break;
                case SortedSetOperation.GEOADD:
                    GeoAdd(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.GEOHASH:
                    GeoHash(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.GEODIST:
                    GeoDistance(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.GEOPOS:
                    GeoPosition(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZRANGE:
                    SortedSetRange(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZREVRANK:
                    SortedSetRank(ref input, ref output, respProtocolVersion, ascending: false);
                    break;
                case SortedSetOperation.ZREMRANGEBYLEX:
                    SortedSetRemoveOrCountRangeByLex(ref input, ref output, op);
                    break;
                case SortedSetOperation.ZREMRANGEBYRANK:
                    SortedSetRemoveRangeByRank(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZREMRANGEBYSCORE:
                    SortedSetRemoveRangeByScore(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZLEXCOUNT:
                    SortedSetRemoveOrCountRangeByLex(ref input, ref output, op);
                    break;
                case SortedSetOperation.ZPOPMIN:
                    SortedSetPopMinOrMaxCount(ref input, ref output, respProtocolVersion, op);
                    break;
                case SortedSetOperation.ZRANDMEMBER:
                    SortedSetRandomMember(ref input, ref output, respProtocolVersion);
                    break;
                case SortedSetOperation.ZSCAN:
                    Scan(ref input, ref output, respProtocolVersion);
                    break;
                default:
                    throw new GarnetException($"Unsupported operation {op} in SortedSetObject.Operate");
            }

            if (sortedSetDict.Count == 0)
                output.OutputFlags |= ObjectOutputFlags.RemoveKey;

            return true;
        }

        /// <inheritdoc />
        public override unsafe void Scan(long start, out List<byte[]> items, out long cursor, int count = 10, byte* pattern = default, int patternLength = 0, bool isNoValue = false)
        {
            cursor = start;
            items = [];

            // Allocation for score to string conversion
            // Based on the reference https://en.wikipedia.org/wiki/IEEE_754-1985
            // This is the maximum number of characters in UTF8 format written to the byte stream by TryFormat
            const int DOUBLE_MAX_STRING_LENGTH = 38;
            Span<byte> doubleValueToByteSpan = stackalloc byte[DOUBLE_MAX_STRING_LENGTH];

            var index = 0;
            if (sortedSetDict.Count < start)
            {
                cursor = 0;
                return;
            }

            var expiredKeysCount = 0;
            foreach (var item in sortedSetDict)
            {
                if (IsExpired(item.Key))
                {
                    expiredKeysCount++;
                    continue;
                }

                if (index < start)
                {
                    index++;
                    continue;
                }

                var addToList = false;
                if (patternLength == 0)
                {
                    items.Add(item.Key);
                    addToList = true;
                }
                else
                {
                    fixed (byte* keyPtr = item.Key)
                    {
                        if (GlobUtils.Match(pattern, patternLength, keyPtr, item.Key.Length))
                        {
                            items.Add(item.Key);
                            addToList = true;
                        }
                    }
                }

                if (addToList)
                {
                    // Double.TryFormat was prefered to convert the value to UTF8 byte array, but is not available before .net 8
                    if (Utf8Formatter.TryFormat(item.Value, doubleValueToByteSpan, out var bytesWritten, default))
                        items.Add(doubleValueToByteSpan.Slice(0, bytesWritten).ToArray());
                    else
                        items.Add(null);
                }

                cursor++;

                // Each item is a pair in the Dictionary but two items in the result List
                if (items.Count == (count * 2))
                    break;
            }

            // Indicates end of collection has been reached.
            if (cursor + expiredKeysCount == sortedSetDict.Count)
                cursor = 0;

        }

        #region Common Methods

        /// <summary>
        /// Compute difference of two dictionaries, with new result
        /// </summary>
        public static Dictionary<byte[], double> CopyDiff(SortedSetObject sortedSetObject1, SortedSetObject sortedSetObject2)
        {
            if (sortedSetObject1 == null)
                return new Dictionary<byte[], double>(ByteArrayComparer.Instance);

            if (sortedSetObject2 == null)
            {
                if (sortedSetObject1.expirationTimes is null)
                {
                    return new Dictionary<byte[], double>(sortedSetObject1.sortedSetDict, ByteArrayComparer.Instance);
                }
                else
                {
                    var directResult = new Dictionary<byte[], double>(ByteArrayComparer.Instance);
                    foreach (var item in sortedSetObject1.sortedSetDict)
                    {
                        if (!sortedSetObject1.IsExpired(item.Key))
                            directResult.Add(item.Key, item.Value);
                    }
                    return directResult;
                }
            }

            var result = new Dictionary<byte[], double>(ByteArrayComparer.Instance);
            foreach (var item in sortedSetObject1.sortedSetDict)
            {
                if (!sortedSetObject1.IsExpired(item.Key) && !sortedSetObject2.IsExpired(item.Key) && !sortedSetObject2.sortedSetDict.ContainsKey(item.Key))
                    result.Add(item.Key, item.Value);
            }
            return result;
        }

        /// <summary>
        /// Remove keys existing in second dictionary, from the first dictionary, if they exist
        /// </summary>
        public static void InPlaceDiff(Dictionary<byte[], double> dict1, SortedSetObject sortedSetObject2)
        {
            Debug.Assert(dict1 != null);

            if (sortedSetObject2 != null)
            {
                foreach (var item in dict1)
                {
                    if (!sortedSetObject2.IsExpired(item.Key) && sortedSetObject2.sortedSetDict.ContainsKey(item.Key))
                        _ = dict1.Remove(item.Key);
                }
            }
        }

        /// <summary>
        /// Tries to get the score of the specified key.
        /// </summary>
        /// <param name="key">The key to get the score for.</param>
        /// <param name="value">The score of the key if found.</param>
        /// <returns>True if the key is found and not expired; otherwise, false.</returns>
        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public bool TryGetScore(byte[] key, out double value)
        {
            value = default;
            if (IsExpired(key))
                return false;

            return sortedSetDict.TryGetValue(key, out value);
        }

        /// <summary>
        /// Gets the count of elements in the sorted set.
        /// </summary>
        /// <returns>The count of elements in the sorted set.</returns>
        public int Count()
        {
            if (!HasExpirableItems())
                return sortedSetDict.Count;

            var expiredKeysCount = 0;
            foreach (var item in expirationTimes)
            {
                if (IsExpired(item.Key))
                    expiredKeysCount++;
            }
            return sortedSetDict.Count - expiredKeysCount;
        }

        /// <summary>
        /// Determines whether the specified key is expired.
        /// </summary>
        /// <param name="key">The key to check for expiration.</param>
        /// <returns>True if the key is expired; otherwise, false.</returns>
        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public bool IsExpired(byte[] key) => expirationTimes is not null && expirationTimes.TryGetValue(key, out var expiration) && expiration < DateTimeOffset.UtcNow.Ticks;

        /// <summary>
        /// Determines whether the sorted set has expirable items.
        /// </summary>
        /// <returns>True if the sorted set has expirable items; otherwise, false.</returns>
        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public bool HasExpirableItems() => expirationTimes is not null;

        #endregion
        private void InitializeExpirationStructures()
        {
            if (expirationTimes is null)
            {
                expirationTimes = new Dictionary<byte[], long>(ByteArrayComparer.Instance);
                expirationQueue = new PriorityQueue<byte[], long>();
                HeapMemorySize += MemoryUtils.DictionaryOverhead + MemoryUtils.PriorityQueueOverhead;
                // No DiskSize adjustment needed yet; wait until keys are added or removed
            }
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        private void UpdateExpirationSize(bool add, bool includePQ = true)
        {
            // Account for dictionary entry and priority queue entry
            var memorySize = IntPtr.Size + sizeof(long) + MemoryUtils.DictionaryEntryOverhead;
            if (includePQ)
                memorySize += IntPtr.Size + sizeof(long) + MemoryUtils.PriorityQueueEntryOverhead;

            if (add)
                HeapMemorySize += memorySize;
            else
            {
                HeapMemorySize -= memorySize;
                Debug.Assert(HeapMemorySize >= MemoryUtils.DictionaryOverhead);
            }
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        private void CleanupExpirationStructuresIfEmpty()
        {
            if (expirationTimes.Count != 0)
                return;

            HeapMemorySize -= (IntPtr.Size + sizeof(long) + MemoryUtils.PriorityQueueEntryOverhead) * expirationQueue.Count;
            HeapMemorySize -= MemoryUtils.DictionaryOverhead + MemoryUtils.PriorityQueueOverhead;
            expirationTimes = null;
            expirationQueue = null;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        private void DeleteExpiredItems()
        {
            if (expirationTimes is null)
                return;
            DeleteExpiredItemsWorker();
        }

        private void DeleteExpiredItemsWorker()
        {
            while (expirationQueue.TryPeek(out var key, out var expiration) && expiration < DateTimeOffset.UtcNow.Ticks)
            {
                if (expirationTimes.TryGetValue(key, out var actualExpiration) && actualExpiration == expiration)
                {
                    _ = expirationTimes.Remove(key);
                    _ = expirationQueue.Dequeue();
                    UpdateExpirationSize(add: false);
                    if (sortedSetDict.TryGetValue(key, out var value))
                    {
                        _ = sortedSetDict.Remove(key);
                        _ = sortedSet.Remove((value, key));
                        UpdateSize(key, add: false);
                    }
                }
                else
                {
                    // The key was not in expirationTimes. It may have been Remove()d.
                    _ = expirationQueue.Dequeue();

                    // Adjust memory size for the priority queue entry removal. No DiskSize change needed as it was not in expirationTimes.
                    HeapMemorySize -= MemoryUtils.PriorityQueueEntryOverhead + IntPtr.Size + sizeof(long);
                }
            }

            CleanupExpirationStructuresIfEmpty();
        }

        private int SetExpiration(byte[] key, long expiration, ExpireOption expireOption)
        {
            if (!sortedSetDict.ContainsKey(key))
                return (int)SortedSetExpireResult.KeyNotFound;

            if (expiration <= DateTimeOffset.UtcNow.Ticks)
            {
                _ = sortedSetDict.Remove(key, out var value);
                _ = sortedSet.Remove((value, key));
                UpdateSize(key, add: false);
                return (int)SortedSetExpireResult.KeyAlreadyExpired;
            }

            InitializeExpirationStructures();

            if (expirationTimes.TryGetValue(key, out var currentExpiration))
            {
                if (expireOption.HasFlag(ExpireOption.NX) ||
                    (expireOption.HasFlag(ExpireOption.GT) && expiration <= currentExpiration) ||
                    (expireOption.HasFlag(ExpireOption.LT) && expiration >= currentExpiration))
                {
                    return (int)SortedSetExpireResult.ExpireConditionNotMet;
                }

                expirationTimes[key] = expiration;
                expirationQueue.Enqueue(key, expiration);

                // LogMemorySize of dictionary entry already accounted for as the key already exists.
                // DiskSize of expiration already accounted for as the key already exists in expirationTimes.
                HeapMemorySize += IntPtr.Size + sizeof(long) + MemoryUtils.PriorityQueueEntryOverhead;
            }
            else
            {
                if ((expireOption & ExpireOption.XX) == ExpireOption.XX || (expireOption & ExpireOption.GT) == ExpireOption.GT)
                    return (int)SortedSetExpireResult.ExpireConditionNotMet;

                expirationTimes[key] = expiration;
                expirationQueue.Enqueue(key, expiration);
                UpdateExpirationSize(add: true);
            }

            return (int)SortedSetExpireResult.ExpireUpdated;
        }

        private int Persist(byte[] key)
        {
            if (!sortedSetDict.ContainsKey(key))
                return -2;
            return TryRemoveExpiration(key) ? 1 : -1;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        private bool TryRemoveExpiration(byte[] key)
        {
            if (expirationTimes is null)
                return false;
            return TryRemoveExpirationWorker(key);
        }

        private bool TryRemoveExpirationWorker(byte[] key)
        {
            if (!expirationTimes.TryGetValue(key, out _))
                return false;

            _ = expirationTimes.Remove(key);

            UpdateExpirationSize(add: false, includePQ: false);
            CleanupExpirationStructuresIfEmpty();
            return true;
        }

        private long GetExpiration(byte[] key)
        {
            if (!sortedSetDict.ContainsKey(key))
                return -2;
            if (expirationTimes is not null && expirationTimes.TryGetValue(key, out var expiration))
                return expiration;
            return -1;
        }

        private KeyValuePair<byte[], double> ElementAt(int index)
        {
            if (HasExpirableItems())
            {
                var currIndex = 0;
                foreach (var item in sortedSetDict)
                {
                    if (IsExpired(item.Key))
                        continue;
                    if (currIndex++ == index)
                        return item;
                }

                throw new ArgumentOutOfRangeException(nameof(index), "index is outside the bounds of the source sequence.");
            }

            return sortedSetDict.ElementAt(index);
        }

        // item's length + overhead to store item + value of type double added to sorted set and dictionary + overhead for those datastructures
        private static long ItemSize(ReadOnlySpan<byte> item)
            => Utility.RoundUp(item.Length, IntPtr.Size) + MemoryUtils.ByteArrayOverhead + (2 * sizeof(double))
                + MemoryUtils.SortedSetEntryOverhead + MemoryUtils.DictionaryEntryOverhead;

        private void UpdateSize(ReadOnlySpan<byte> item, bool add = true)
        {
            var memorySize = ItemSize(item);

            if (add)
                HeapMemorySize += memorySize;
            else
            {
                HeapMemorySize -= memorySize;
                Debug.Assert(HeapMemorySize >= MemoryUtils.SortedSetOverhead + MemoryUtils.DictionaryOverhead);
            }
        }

        /// <summary>
        /// Result of an expiration operation.
        /// </summary>
        enum SortedSetExpireResult
        {
            /// <summary>
            /// The key was not found.
            /// </summary>
            KeyNotFound = -2,

            /// <summary>
            /// The expiration condition was not met.
            /// </summary>
            ExpireConditionNotMet = 0,

            /// <summary>
            /// The expiration was updated.
            /// </summary>
            ExpireUpdated = 1,

            /// <summary>
            /// The key was already expired.
            /// </summary>
            KeyAlreadyExpired = 2,
        }
    }
}