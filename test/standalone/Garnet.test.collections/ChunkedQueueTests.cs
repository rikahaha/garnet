// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

using System;
using System.Collections.Generic;
using Garnet.server;
using NUnit.Framework;
using NUnit.Framework.Legacy;

namespace Garnet.test
{
    /// <summary>Research prototype (ckpt-gc): <see cref="ChunkedQueue{T}"/> behaves like a list with removal from the front.</summary>
    [TestFixture]
    public class ChunkedQueueTests
    {
        [TestCase(1)]
        [TestCase(2)]
        public void MatchesAListUnderRandomAddsAndFrontRemovals(int seed)
        {
            var rng = new Random(seed);
            var queue = new ChunkedQueue<(int Epoch, int Slot, long Id)>();  // 16-byte elements: 4096 per chunk
            var list = new List<(int, int, long)>();
            for (var round = 0; round < 200; round++)
            {
                var adds = rng.Next(0, 20000);
                for (var i = 0; i < adds; i++)
                {
                    var item = (round, rng.Next(), rng.NextInt64());
                    queue.Add(item);
                    list.Add(item);
                }
                var removes = rng.Next(0, list.Count + 1);
                if (rng.Next(10) == 0) removes = list.Count;  // sometimes empty it
                queue.RemoveFirst(removes);
                list.RemoveRange(0, removes);
                if (rng.Next(25) == 0)
                {
                    queue.Clear();
                    list.Clear();
                }
                ClassicAssert.AreEqual(list.Count, queue.Count);
                for (var i = 0; i < list.Count; i += Math.Max(1, list.Count / 50))
                    ClassicAssert.AreEqual(list[i], queue[i]);
                if (list.Count > 0)
                    ClassicAssert.AreEqual(list[^1], queue[list.Count - 1]);
            }
            _ = Assert.Throws<ArgumentOutOfRangeException>(() => _ = queue[queue.Count]);
        }

        [Test]
        public void ReferencesAreDroppedOnRemoval()
        {
            var queue = new ChunkedQueue<(int, byte[])>();
            var weak = new List<WeakReference>();
            for (var i = 0; i < 10000; i++)
            {
                var key = new byte[16];
                weak.Add(new WeakReference(key));
                queue.Add((i, key));
            }
            queue.RemoveFirst(6000);
            queue.Clear();
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
            ClassicAssert.IsTrue(weak.TrueForAll(w => !w.IsAlive), "removed elements still referenced");
        }
    }
}
