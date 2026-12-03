// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

using System;
using System.Collections.Generic;
using System.Runtime.CompilerServices;

namespace Garnet.server
{
    /// <summary>
    /// Research prototype (ckpt-gc): an append-only list of fixed-size chunks with removal from the front, for the member store's
    /// delta bookkeeping (change list, deleted keys, captured slots). Unlike <see cref="List{T}"/> it never reallocates and copies a
    /// large backing array as it grows: each chunk stays below the large-object-heap threshold, and chunks released from the front
    /// or by <see cref="Clear"/> are kept for reuse, so steady checkpointing allocates little.
    /// </summary>
    /// <remarks>Not thread-safe; the member store uses it under its gate.</remarks>
    internal sealed class ChunkedQueue<T>
    {
        const int ChunkBytes = 64 * 1024;  // below the 85,000-byte LOH threshold
        const int MaxSpareChunks = 64;

        readonly int chunkSize;
        readonly List<T[]> chunks = new();
        readonly Stack<T[]> spare = new();
        int head;   // index of the first element within chunks[0]
        int count;

        public ChunkedQueue() => chunkSize = Math.Max(16, ChunkBytes / Unsafe.SizeOf<T>());

        public int Count => count;

        public T this[int index]
        {
            get
            {
                if ((uint)index >= (uint)count)
                    throw new ArgumentOutOfRangeException(nameof(index));
                var p = head + index;
                return chunks[p / chunkSize][p % chunkSize];
            }
        }

        public void Add(T item)
        {
            var p = head + count;
            var c = p / chunkSize;
            if (c == chunks.Count)
                chunks.Add(Rent());
            chunks[c][p % chunkSize] = item;
            count++;
        }

        /// <summary>Remove the first <paramref name="n"/> elements; later elements' indices drop by <paramref name="n"/>.</summary>
        public void RemoveFirst(int n)
        {
            if (n <= 0)
                return;
            if (n >= count)
            {
                Clear();
                return;
            }
            if (RuntimeHelpers.IsReferenceOrContainsReferences<T>())
            {
                // Drop references held by the removed elements of the first chunk that is kept.
                var p = head;
                for (var i = 0; i < n; i++, p++)
                    chunks[p / chunkSize][p % chunkSize] = default;
            }
            head += n;
            count -= n;
            var whole = head / chunkSize;
            for (var i = 0; i < whole; i++)
                Return(chunks[i]);
            chunks.RemoveRange(0, whole);
            head -= whole * chunkSize;
        }

        public void Clear()
        {
            foreach (var chunk in chunks)
                Return(chunk);
            chunks.Clear();
            head = count = 0;
        }

        T[] Rent() => spare.Count > 0 ? spare.Pop() : new T[chunkSize];

        void Return(T[] chunk)
        {
            if (RuntimeHelpers.IsReferenceOrContainsReferences<T>())
                Array.Clear(chunk);
            if (spare.Count < MaxSpareChunks)
                spare.Push(chunk);
        }
    }
}
