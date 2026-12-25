"""Every chunk's text hash with its document and place, to match Kaggle's vectors
(keys.npy, top.npz) with the chunks of the loaded index.

usage: PYTHONPATH=pkgdir chunk_keys.py all_documents.zip out.npz
       (pkgdir holds the copy of the product code that kaggle_pack.py packs)
"""
import multiprocessing
import re
import sys
import zipfile

import kaggle_embed as embed
import numpy as np


def keys(names):
    return [(n, [embed.key(t) for t in embed.chunk_texts.texts(embed.archive().read(n))]) for n in names]


if __name__ == "__main__":
    embed.compare.ZIP = sys.argv[1]
    names = sorted(i.filename for i in zipfile.ZipFile(sys.argv[1]).infolist()
                   if not i.is_dir() and re.search("dsid_[0-9a-f]{32}__", i.filename))
    docs, key, doc, place = [], [], [], []
    with multiprocessing.get_context("fork").Pool(6) as pool:
        for part in pool.imap(keys, [names[i:i + 500] for i in range(0, len(names), 500)]):
            for name, found in part:
                key += found
                doc += [len(docs)] * len(found)
                place += range(len(found))
                docs.append(re.search("(dsid_[0-9a-f]{32})__", name)[1])
    np.savez(sys.argv[2], docs=np.array(docs), key=np.frombuffer(b"".join(key), ">u8").astype("<u8"),
             doc=np.array(doc, "int32"), place=np.array(place, "int32"))
    print(len(docs), "documents,", len(key), "chunks")
