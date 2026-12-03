// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using Garnet.server;
using NUnit.Framework;
using NUnit.Framework.Legacy;

namespace Garnet.test
{
    /// <summary>
    /// Research prototype (ckpt-delta): a delta read from the change list, applied to the previous view's contents, must give exactly
    /// the contents at the new view's boundary, with writes (score changes, deletes, re-inserts of the same member) before the
    /// boundary, after it, and while the delta is being read. Compared member by member, not only by count.
    /// </summary>
    [TestFixture]
    public class SortedSetMemberStoreDeltaTests
    {
        const int Keys = 2000;

        internal static byte[] K(int i) => Encoding.ASCII.GetBytes($"k{i}");

        internal static Dictionary<string, double> ReadAll(SortedSetMemberStore store, SortedSetMemberStore.View view)
        {
            var result = new Dictionary<string, double>();
            var rows = new List<(byte[] Key, double Score)>();
            while (!store.Done(view))
            {
                store.ReadInto(view, rows);
                foreach (var (k, v) in rows) result.Add(Encoding.ASCII.GetString(k), v);
            }
            return result;
        }

        static void AssertSame(Dictionary<string, double> expected, Dictionary<string, double> actual, string what)
        {
            var missing = expected.Where(kv => !actual.ContainsKey(kv.Key)).Take(5).ToList();
            var extra = actual.Where(kv => !expected.ContainsKey(kv.Key)).Take(5).ToList();
            var wrong = expected.Where(kv => actual.TryGetValue(kv.Key, out var v) && v != kv.Value).Take(5).Select(kv => (kv.Key, kv.Value, actual[kv.Key])).ToList();
            if (missing.Count + extra.Count + wrong.Count > 0)
                Assert.Fail($"{what}: expected {expected.Count}, got {actual.Count}; missing [{string.Join(", ", missing)}] extra [{string.Join(", ", extra)}] wrong [{string.Join(", ", wrong)}]");
        }

        internal sealed class Model
        {
            readonly SortedSetMemberStore store;
            readonly Random rng;
            public readonly Dictionary<string, double> State = new();

            public Model(SortedSetMemberStore store, int seed) => (this.store, this.rng) = (store, new Random(seed));

            public void Ops(int n, int hotKeys)
            {
                for (var i = 0; i < n; i++)
                {
                    // Hot keys get repeated changes, deletes and re-inserts of the same member.
                    var k = rng.Next(4) == 0 ? rng.Next(hotKeys) : rng.Next(Keys);
                    var key = K(k);
                    var name = $"k{k}";
                    switch (rng.Next(10))
                    {
                        case < 6:
                            var score = rng.Next(1_000_000) / 8.0;
                            store[key] = score;
                            State[name] = score;
                            break;
                        case < 9:
                            ClassicAssert.AreEqual(State.Remove(name), store.Remove(key));
                            break;
                        default:
                            // Delete and re-insert the same member right away.
                            _ = store.Remove(key);
                            store[key] = -k;
                            State[name] = -k;
                            break;
                    }
                }
            }
        }

        [TestCase(1)]
        [TestCase(2)]
        [TestCase(3)]
        public void ChangeListDeltaGivesBoundaryContents(int seed)
        {
            var store = new SortedSetMemberStore(memberMode: true, trackChanges: true);
            var model = new Model(store, seed);
            model.Ops(5000, hotKeys: 50);

            // First view: a full read becomes the base.
            var view = store.TryOpenView(owner: this);
            var expected = new Dictionary<string, double>(model.State);
            model.Ops(300, hotKeys: 50);  // after the boundary
            var persisted = ReadAll(store, view);
            AssertSame(expected, persisted, "full read");
            store.CommitChainFile(view, store.AllocateSeq(), full: true);
            store.Close(view);

            var listReads = 0;
            for (var round = 0; round < 10; round++)
            {
                // Mostly small rounds (deltas); every fourth round changes more than a quarter of the set, which drops the change
                // list and the base, so the next write must be full, as the real writer decides.
                model.Ops(round % 4 == 3 ? 3000 : 200, hotKeys: 50);
                view = store.TryOpenView(owner: this);
                expected = new Dictionary<string, double>(model.State);
                model.Ops(150, hotKeys: 50);  // after the boundary, before the read starts

                if (!store.TryBeginChangeListRead(view))
                {
                    ClassicAssert.AreEqual(0, store.BaseSeq, $"round {round}: change list refused although there is a base");
                    persisted = ReadAll(store, view);
                    AssertSame(expected, persisted, $"round {round} (full)");
                    store.CommitChainFile(view, store.AllocateSeq(), full: true);
                    store.Close(view);
                    continue;
                }
                listReads++;
                ClassicAssert.IsTrue(store.BaseIntact(view));
                var deletes = new List<string>();
                var keyBatch = new List<byte[]>();
                while (true)
                {
                    store.ReadDeletedKeys(view, keyBatch, max: 7);
                    if (keyBatch.Count == 0) break;
                    deletes.AddRange(keyBatch.Select(Encoding.ASCII.GetString));
                }
                var upserts = new List<(string, double)>();
                var rows = new List<(byte[] Key, double Score)>();
                var batches = 0;
                while (!store.Done(view))
                {
                    store.ReadChanged(view, rows, maxMembers: 16);
                    upserts.AddRange(rows.Select(r => (Encoding.ASCII.GetString(r.Key), r.Score)));
                    if (++batches % 3 == 0)
                        model.Ops(50, hotKeys: 50);  // while the delta is being read
                }

                // Apply the delta to the previous contents as recovery does: deletes, then upserts.
                foreach (var d in deletes) _ = persisted.Remove(d);
                foreach (var (k, v) in upserts) persisted[k] = v;
                AssertSame(expected, persisted, $"round {round}");
                ClassicAssert.AreEqual(upserts.Count, upserts.Select(u => u.Item1).Distinct().Count(), "a member was emitted twice");

                store.CommitChainFile(view, store.AllocateSeq(), full: false);
                store.Close(view);

                // After closing, the store holds exactly the live contents (nothing retained for the view leaks).
                CollectionAssert.AreEquivalent(model.State, store.ToDictionary(kv => Encoding.ASCII.GetString(kv.Key), kv => kv.Value));
                ClassicAssert.AreEqual(model.State.Count, store.Count);
            }
            ClassicAssert.GreaterOrEqual(listReads, 6);
        }

        /// <summary>
        /// A base dropped by foreground deletes after a view opened (and before its writer reads the base) is seen by the writer as
        /// not intact, in one consistent read, so it writes a full file instead of a delta whose header names base 0.
        /// </summary>
        [Test]
        public void BaseDroppedAfterViewOpensIsSeenAsNotIntact()
        {
            var store = new SortedSetMemberStore(memberMode: true, trackChanges: true);
            for (var i = 0; i < Keys; i++) store[K(i)] = i;
            var view = store.TryOpenView(owner: this);
            _ = ReadAll(store, view);
            var seq = store.AllocateSeq();
            store.CommitChainFile(view, seq, full: true);
            store.Close(view);

            view = store.TryOpenView(owner: this);
            ClassicAssert.IsTrue(store.TryGetBase(view, out var b0, out var c0, out var d0));
            ClassicAssert.AreEqual((seq, seq, 0), (b0, c0, d0));

            // Deleting more than a quarter of the set (+1024) drops the base while the view is open.
            for (var i = 0; i < Keys - 10; i++) _ = store.Remove(K(i));
            ClassicAssert.IsFalse(store.TryGetBase(view, out var b1, out var c1, out _));
            ClassicAssert.AreEqual((0L, 0L), (b1, c1));
            ClassicAssert.IsFalse(store.TryBeginChangeListRead(view));
            store.Close(view);
        }

        /// <summary>
        /// Once the base is dropped while a view is open (clearing deferred to the close), further changes and deletes do not grow the
        /// change list or the deleted-key list; both are empty after the view closes.
        /// </summary>
        [Test]
        public void ListsStopGrowingOnceTheBaseIsDropped()
        {
            var store = new SortedSetMemberStore(memberMode: true, trackChanges: true);
            for (var i = 0; i < Keys; i++) store[K(i)] = i;
            var view = store.TryOpenView(owner: this);
            _ = ReadAll(store, view);
            store.CommitChainFile(view, store.AllocateSeq(), full: true);
            store.Close(view);

            view = store.TryOpenView(owner: this);
            for (var i = 0; i < Keys - 10; i++) _ = store.Remove(K(i));   // drops the base (deferred clearing)
            ClassicAssert.IsFalse(store.BaseIntact(view));
            var atDrop = store.BookkeepingCounts;
            for (var i = 0; i < 5000; i++) store[K(100000 + i)] = i;      // inserts: changes after the drop
            for (var i = Keys - 10; i < Keys; i++) _ = store.Remove(K(i)); // more deletes after the drop
            ClassicAssert.AreEqual(atDrop, store.BookkeepingCounts);
            store.Close(view);
            ClassicAssert.AreEqual((0, 0), store.BookkeepingCounts);
        }

        [Test]
        public void ClosingAnUnreadViewReleasesRetainedMembers()
        {
            var store = new SortedSetMemberStore(memberMode: true, trackChanges: true);
            var model = new Model(store, seed: 9);
            model.Ops(3000, hotKeys: 20);
            for (var i = 0; i < 5; i++)
            {
                var view = store.TryOpenView(owner: this);
                model.Ops(800, hotKeys: 20);  // captures old scores and retains deleted members
                store.Close(view);            // never read
                CollectionAssert.AreEquivalent(model.State, store.ToDictionary(kv => Encoding.ASCII.GetString(kv.Key), kv => kv.Value));
            }
            // A full read after all that still sees exactly the boundary contents.
            var last = store.TryOpenView(owner: this);
            var expected = new Dictionary<string, double>(model.State);
            model.Ops(500, hotKeys: 20);
            CollectionAssert.AreEquivalent(expected, ReadAll(store, last));
            store.Close(last);
        }
    }
}
