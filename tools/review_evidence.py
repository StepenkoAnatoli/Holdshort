"""Summarize independent checks for one pinned revision. Never issues a verdict."""
import atexit
import codecs
import errno
import io
import json
import os
import re
import sys
import threading
import time
import unicodedata

CHECKS = ("correctness", "coverage", "documentation", "verification", "independent")
USAGE = "usage: python tools/review_evidence.py PIN LIVE < checks.json"
DEPTH = 500  # input whose arrays and objects nest deeper is refused before it is parsed (see too_deep())
LOST = None  # why the last main() could not write its report; None when it did, or when the reader went away


# Unicode's Default_Ignorable_Code_Point property: invisible, so a name written with one is still the same name. Taken
# from Unicode 17.0's DerivedCoreProperties.txt (the same in 15.1 and 16.0), adjacent ranges merged; it includes
# unassigned code points (U+2065, U+FFF0..U+FFF8 and most of U+E0000..U+E0FFF), so no category rule can stand for it.
DEFAULT_IGNORABLE = ((0x00AD,0x00AD),(0x034F,0x034F),(0x061C,0x061C),(0x115F,0x1160),(0x17B4,0x17B5),(0x180B,0x180F),
                     (0x200B,0x200F),(0x202A,0x202E),(0x2060,0x206F),(0x3164,0x3164),(0xFE00,0xFE0F),(0xFEFF,0xFEFF),
                     (0xFFA0,0xFFA0),(0xFFF0,0xFFF8),(0x1BCA0,0x1BCA3),(0x1D173,0x1D17A),(0xE0000,0xE0FFF))
# Characters the Unicode Standard describes as blank or as having no appearance of their own, which no property marks
# and which are not default-ignorable, so the table above keeps them: U+2800 braille pattern blank ("imaged as a
# fixed-width blank in many fonts", NamesList.txt), U+13441 and U+13442 Egyptian hieroglyph full and half blank
# ("rendered as whitespace", section 11.4 of the Unicode 15.0 core specification), U+16FE4 Khitan small script filler
# (a format control, 18.12) and U+1D159 musical symbol null notehead ("no distinct visual appearance of its own", 21.2).
# A font may draw others blank; those still show.
BLANK = (0x2800,0x13441,0x13442,0x16FE4,0x1D159)


def visible(c):
    """A character that shows in a name: a letter, mark, number, punctuation or symbol (general category L, M, N, P or
    S) that is not default-ignorable or BLANK. Spaces and other separators (Z), and control, format, surrogate,
    private-use and unassigned code points (C), do not."""
    o = ord(c)
    return unicodedata.category(c)[0] in "LMNPS" and o not in BLANK and not any(a<=o<=b for a,b in DEFAULT_IGNORABLE)


def who(row):
    """The row's reviewer as one identity for the reuse rule: only what shows in the name, compared by Unicode's
    compatibility caseless match (D146 in chapter 3 of the Unicode Standard: NFKD(casefold(NFKD(casefold(NFD(name)))))),
    taken on the name as written. What does not show is dropped after D146, where compatibility forms have decomposed
    (U+00A8 is a space and U+0308), and NFKD then puts in canonical order the marks a dropped character kept apart.
    U+0345 is the one combining mark whose case folding is a starter (U+03B9); D146's NFD puts it after the other marks
    on its base before it folds. So that a dropped character, a compatibility form or a capital (U+0399) cannot leave a
    folded iota on either side of those marks, every U+03B9 is ordered as U+0345 there. A name, its NFC, NFD, NFKC and
    NFKD, any spelling D146 matches with it, and the name with a space or a joiner added are then one identity (D146
    keeps U+0131 dotless i apart from I, as Unicode's default case folding does). Matching two spellings only adds a
    gap; failing to match them would let a reused reviewer read clean."""
    v = row.get("reviewer")
    if not isinstance(v,str):
        return v
    n = unicodedata.normalize
    v = n("NFKD",n("NFKD",n("NFD",v).casefold()).casefold())
    return n("NFKD","".join(filter(visible,v)).replace("\u03b9","\u0345"))


def unique(pairs):
    """json object_pairs_hook: refuse an object that repeats a key, which json.load would resolve last-wins."""
    keys = [k for k,_ in pairs]
    if len(set(keys))!=len(keys):
        raise ValueError("Duplicate key in a JSON object")
    return dict(pairs)


def constant(name):
    """json parse_constant: refuse NaN, Infinity and -Infinity, which json.load reads although they are not JSON."""
    raise ValueError(name+" is not JSON")


def finite(text):
    """json parse_float: refuse a number too large for a float, such as 1e400, which json.load reads as infinity."""
    value = float(text)
    if value in (float("inf"),float("-inf")):
        raise ValueError(text+" is too large for a float")
    return value


def too_deep(text):
    """Whether arrays and objects nest more than DEPTH deep in `text`, the top level counting as one and brackets in
    strings not counting (bytes are read as Latin-1, which keeps every ASCII byte in its place). json.loads recurses
    once per level, and on Python 3.12 and 3.13 a stack of 1 MB or less overflows before its recursion limit is reached:
    the interpreter crashed (exit 139, no message) instead of refusing. A string still open at the end of the text runs
    to the end. Only quotes, escapes and brackets are visited, and whether the scan is inside a string is a flag: a
    pattern that matched each string whole, as a group repeated once per character, kept state for every character of
    it (about 150 bytes each), so a clean record with an 8 MB evidence string used over 1 GB and failed with
    MemoryError where memory was limited. An escape outside a string is not JSON, and json.loads stops at it."""
    if isinstance(text,bytes):
        text = text.decode("latin-1")
    if text.count("[")+text.count("{")<=DEPTH:  # too few brackets to nest that deep
        return False
    level, quoted = 0, False
    for token in re.finditer(r'(?s)\\.|["\[\]{}]',text):
        token = token.group()
        if token=='"':
            quoted = not quoted
        elif not quoted and token in "[]{}":  # an escape is two characters, so never in "[]{}"
            level += 1 if token in "[{" else -1
            if level>DEPTH:
                return True
    return False


def read_all(stream):
    """Everything on `stream` to its end. On a non-blocking stdin (O_NONBLOCK, which whoever shares the pipe can set),
    read() returns None before anything has arrived and only what has arrived so far after that: a clean record
    followed later by more text read clean although the whole is not JSON. Read on, waiting until there is more, to
    the end (read() returns empty), waiting a moment whenever there is nothing yet. Not in select(), which takes no
    pipe on Windows (OSError) and no descriptor from FD_SETSIZE (1024) up elsewhere (ValueError), so a stream it
    could not take refused a whole, valid record. A codecs reader over such a stdin raises TypeError instead when its
    stream has nothing yet (it adds the None to the bytes it holds), and the input was refused (Codex on cb8a341);
    nothing_yet() says when that TypeError means nothing yet, and then it is waited for too."""
    chunks = []
    while True:
        try:
            chunk = stream.read()
        except BlockingIOError:
            chunk = None
        except TypeError as error:
            if not nothing_yet(error):
                raise
            chunk = None
        if chunk is None:
            time.sleep(0.01)
        elif chunk:
            chunks.append(chunk)
        else:
            return chunk.join(chunks)


def nothing_yet(error):
    """Whether `error`, the TypeError that read_all()'s read raised, means only that the stream under a codecs reader has
    nothing yet, so that reading again loses nothing. codecs.StreamReader.read adds what its stream returned, `newdata`,
    to the bytes it holds, and None, which a non-blocking stream returns when there is nothing yet, raises TypeError
    there before anything is changed: what it decoded stays in its buffers for the next read. So it is that read's own
    frame that is asked, called by read_all() directly or as a codecs.StreamReaderWriter's reader, and only a `newdata`
    of None is waited for. The kind of reader and the descriptor's flag were asked instead, and a decoder's TypeError
    was taken for nothing yet: what it could not decode was dropped, and the rest read as the whole (GPT on 40a7a6c).
    The flag could also change between the look and the read (break test of 4af12f1). A reader of another kind (the CJK
    codecs' readers, one with a read of its own) may drop what it decoded, so its input is refused, as is that of a
    reader over a text stream, whose str raises the same TypeError every time."""
    below = error.__traceback__.tb_next  # the first is read_all()'s own
    if below is not None and below.tb_frame.f_code is codecs.StreamReaderWriter.read.__code__:
        below = below.tb_next
    return (below is not None and below.tb_frame.f_code is codecs.StreamReader.read.__code__
            and below.tb_frame.f_locals.get("newdata",error) is None)


def gaps(pin, live, rows):
    for sha in (pin,live):
        if not isinstance(sha,str) or not re.fullmatch("[0-9a-f]{40}",sha):
            raise ValueError("Supply the full lowercase SHA")
    if not isinstance(rows,list):
        raise ValueError("Supply an array of rows")
    by = {}
    issues = []
    for row in rows:
        if not isinstance(row,dict) or "check" not in row:
            raise ValueError("Each row must be an object with a check")
        name = row["check"]
        if name not in CHECKS or name in by:
            raise ValueError("Duplicate or unknown check")
        by[name] = row
        if row.get("sha")!=pin or row.get("passed") is not True:
            issues.append(name+" failed or stale")
        for key in ("evidence","reviewer"):  # nothing that shows is missing too
            if not isinstance(row.get(key),str) or not any(map(visible,row[key])):
                issues.append(name+" missing "+key)
    issues.extend("missing "+k for k in CHECKS if k not in by)
    if "independent" in by:
        same = who(by["independent"])
        if any(who(r)==same for k,r in by.items() if k!="independent"):
            issues.append("independent reviewer reused")
    # Last, so refused input is refused whatever LIVE says.
    return ["SUPERSEDED"] if live!=pin else issues


def main(argv, stdin, stdout):
    """Exit status for one run: 0 no gaps, 2 gaps. Refused input raises (exit 1).

    A report that a non-blocking descriptor cannot take whole is not written, as when the disk is full: while main()
    writes it to an unbuffered text stream, its own writes to the io.FileIO under it are checked (see loud()). If the
    report cannot be written and stdout is sys.stdout (or None, which print() reads as sys.stdout), sys.stdout is
    flushed, and if that fails too, it holds what could not be written: it is set to None and closed (see take_out()),
    and sys.stderr too
    if it is the same stream, or another object over its buffer that then cannot be flushed either, so the
    interpreter's final flush cannot turn the exit into 120. A caller running main() in its own process then finds
    them None, and its later print() writes nothing; one that can still be flushed stays, with nothing left in it.
    That flush can write the report after all, if the descriptor takes it by then (a full pipe whose reader made room):
    LOST still says that it was not written, since whether the stream held all of it is not known here.
    Another stream given as stdout is left as it is, also one over sys.stdout's buffer or descriptor: what could not
    be written stays in it, for its owner to discard. LOST is then set to why, unless the reader went away (a broken
    pipe); main() writes nothing about it to stderr, which the command line does."""
    global LOST
    LOST = None
    if len(argv)!=2:
        raise SystemExit(USAGE)
    if stdin is None:  # the interpreter sets sys.stdin to None when descriptor 0 is closed
        raise SystemExit("stdin is closed: "+USAGE)
    if stdin.isatty():  # a file named as an argument would otherwise wait on the terminal
        raise SystemExit("pipe the rows on stdin: "+USAGE)
    # JSON is UTF-8 whatever the locale: decoded in the locale's encoding, a non-ASCII reviewer spelled otherwise would
    # not compare equal, and invalid UTF-8 would be read as text. Bytes are decoded as UTF-8 whichever stream gave them,
    # its buffer or a binary stream given as stdin itself (io.BytesIO, sys.stdin.buffer): json.loads would otherwise
    # read UTF-16 and UTF-32 too. A stream that gives text is read as it is, if UTF-8 can hold it: a lone surrogate,
    # which a reader decoding with errors="surrogateescape" makes of a byte that is not UTF-8, is not JSON in UTF-8.
    raw = getattr(stdin,"buffer",None)
    text = read_all(stdin if raw is None else raw)
    if isinstance(text,(bytes,bytearray)):
        text = bytes(text).decode("utf-8")
    else:
        text.encode("utf-8")  # UnicodeEncodeError, a ValueError, for text UTF-8 cannot hold
    if too_deep(text):
        raise ValueError("Nested more than %d deep" % DEPTH)
    found = gaps(argv[0],argv[1],json.loads(text,object_pairs_hook=unique,parse_constant=constant,parse_float=finite))
    report = json.dumps({"gaps":found})
    if stdout is None and sys.stdout is None:
        # Descriptor 1 closed before the interpreter started: print() to no stream writes nothing, and says nothing.
        LOST = "stdout is closed"
        return 2 if found else 0
    out = sys.stdout if stdout is None else stdout
    raw = unbuffered(out)
    try:
        checked = None if raw is None else loud(raw)
        try:
            print(report,file=out,flush=True)
        finally:
            if checked is not None:
                quiet(raw,checked)
    except (OSError, ValueError, TypeError) as error:
        # A reader that went away (a broken pipe, `| head`) chose not to read: that loss is silent. Any other is
        # recorded, and the command line says so on stderr (GPT on 4dbfe5b: a full disk lost the report unsaid).
        if not isinstance(error,BrokenPipeError):
            LOST = "%s: %s" % (type(error).__name__,error)
        # The report could not be written: the reader went away or the descriptor is closed (OSError), the stream
        # is closed or detached (ValueError), or it takes only bytes (TypeError: sys.stdout.buffer set as sys.stdout,
        # or io.BytesIO given to main()), which exited 1 as if the rows were refused. The exit status still reports
        # the result. What could not be written
        # can stay in the stream, and the interpreter's final flush of sys.stdout would fail on it again and turn the
        # exit into 120, so a failed stream that still cannot be flushed is taken out of sys.stdout: that flush skips
        # None. One that can be flushed holds nothing and stays, so nothing keeps or closes it behind its owner's back
        # (GPT on 8330d35: a list that kept each stream taken out open, descriptor and all, grew in a caller).
        if stdout is None or stdout is sys.stdout:  # print() reads None as sys.stdout
            failed = sys.stdout
            flushable("stdout")
            # Another object over the same buffer (sys.stdout.buffer set as sys.stderr, or a text stream or a codecs
            # writer over it) holds what could not be written too, and the final flush of it turned the exit into 120
            # (break tests of 9c3779d and 5ecca54). Flushed, it is taken out only if that fails: one that can still
            # write stays. A sys.stderr that shares no layer with sys.stdout is the caller's, and is not touched.
            if sys.stderr is not None and shares_a_layer(sys.stderr,failed):
                flushable("stderr")
    return 2 if found else 0


def layers(stream):
    """`stream` and each object it writes through, down to the bottom: a text stream's .buffer (io.TextIOWrapper), a
    codecs writer's .stream (codecs.getwriter(), codecs.StreamReaderWriter), and so on, at most 8 deep. With .buffer
    alone, a codecs writer over sys.stdout's buffer set as sys.stderr stayed, and the final flush of it turned the exit
    into 120 (break test of 5ecca54). A codecs writer hands an attribute it lacks on to its .stream, so its .buffer is
    the .buffer of the layer under it: its .stream is read first, or that layer is skipped (break test of 4af12f1: a
    writer of the caller's own under it was never seen by plain()). An attribute that cannot be read (a detached
    stream, or a property that raises) ends the walk there, so it cannot turn a result into a refusal."""
    found = []
    while stream is not None and len(found)<8 and all(stream is not seen for seen in found):
        found.append(stream)
        try:
            codec = isinstance(stream,(codecs.StreamWriter,codecs.StreamReaderWriter))
            inner = None if codec else getattr(stream,"buffer",None)
            stream = getattr(stream,"stream",None) if inner is None else inner
        except Exception:
            break
    return found


def shares_a_layer(one, other):
    """Whether `one` and `other` write through a common object, so what one could not write is pending in the other."""
    return any(a is b for a in layers(one) for b in layers(other))


def take_out(stream):
    """Set each of sys.stdout and sys.stderr that is `stream`, a stream that cannot be flushed, to None, and close it.
    The interpreter's final flush skips None, and on a stream that could not be written it would fail again and turn
    the exit into 120. Both names are checked, so a stream that is both (a launcher's sys.stderr = sys.stdout, or the
    reverse) does not stay behind under the other. Closed here, by hand, it stays closed whatever its close() raises
    (its descriptor with it if the stream owns it, as os.fdopen(1, "w") does), and teardown finds nothing left to
    fail: left open, sys.stdout may have been the last reference to a stream a caller made itself, and when it was
    finalized its close() failed again on what could not be written; Python 3.13 and later (3.10 to 3.12 in
    development mode) logged that to sys.stderr, where the README promises a broken pipe is silent (Codex P3 on
    8330d35), and on a stderr that could not take it either (2>&1 into the same dead pipe) the final flush turned the
    exit into 120 (break test of 7e5f599)."""
    for name in ("stdout","stderr"):
        if getattr(sys,name) is stream:
            setattr(sys,name,None)
    try:
        stream.close()
    except Exception:
        pass


def flushable(name):
    """Flush sys.stdout or sys.stderr (`name`), and take it out if that fails: a pipe whose reader is gone, a closed
    descriptor, or a stream closed or detached. Otherwise the final flush would turn any exit, a refusal's 1 as well
    as 0 or 2, into 120."""
    stream = getattr(sys,name)
    if stream is not None:
        try:
            stream.flush()
        except (OSError, ValueError):
            take_out(stream)


def unbuffered(stream):
    """The io.FileIO that `stream` writes straight through to, if it does: walked by layers(), an unbuffered text stream
    as python -u (PYTHONUNBUFFERED) makes sys.stdout, or a codecs writer over sys.stdout.buffer then (Codex on
    ee3ce15), or a chain of such writers. On a non-blocking descriptor (O_NONBLOCK, which whoever shares the pipe can
    set) io.FileIO.write takes only what fits and returns how much (None for nothing), and neither a text stream nor a
    codecs writer looks, so the report was lost with exit 0 or 2 and nothing said (GPT on 8330d35, Codex on e300c0f).
    Each layer above the io.FileIO must be plain() (GPT on f1960e4: a subclass was taken on trust): one that may write
    again what a write that raised did not take would write the same bytes twice. A buffered stream raises
    BlockingIOError itself, and layers() stops at it, since a raise from below it would make it write the bytes twice.
    None for any other stream, for an io.FileIO subclass, for an io.FileIO whose write is already an attribute of its
    own, and for a stream whose layers cannot be read."""
    try:
        found = layers(stream)
        raw = found[-1] if len(found)>1 else None
        if type(raw) is not io.FileIO or "write" in vars(raw) or not all(map(plain,found[:-1])):
            return None
        return raw
    except Exception:
        return None


def plain(layer):
    """Whether `layer` is a writer whose write and flush are known to drop what a write below them that raised did not
    take, never writing it again: an io.TextIOWrapper itself, or a codecs writer (codecs.getwriter()) that uses
    codecs.StreamWriter's own write, writelines and flush, as the standard library's single-byte and UTF codecs do. A
    subclass of the caller's own, one with any of these set on the instance, a codecs.StreamReaderWriter (its writer is
    another object) and the CJK codecs' writers (a write of their own) are not."""
    names = ("write","writelines","flush")
    try:
        if any(name in vars(layer) for name in names):
            return False
    except TypeError:  # no instance attributes at all
        pass
    if type(layer) is io.TextIOWrapper:
        return True
    return isinstance(layer,codecs.StreamWriter) and all(
        getattr(type(layer),name,None) is getattr(codecs.StreamWriter,name,None) for name in names)


def loud(raw):
    """Set on the io.FileIO `raw` a write that raises, as an io.BufferedWriter's does, when the descriptor does not
    take a write of this thread's whole, so that main() records the report as lost. After a short count it writes the
    rest, as an io.BufferedWriter does, so that a descriptor that blocks raises its own error (a disk that filled up,
    ENOSPC; a file size limit, EFBIG), and BlockingIOError only when the descriptor takes nothing more (None, as a
    non-blocking one does, or 0): the short count itself raised BlockingIOError, and the line said "[Errno 11]" for
    a full disk (break test of 4af12f1). It is set on the instance, where the text stream over it looks the method
    up, and returned for quiet(). The text stream still
    writes the bytes, in its own encoding, from its encoder's state and with its own line ends (Codex on 080a9df:
    written below it, they were not). The write waits for nothing, and another thread's write is io.FileIO's own
    (GPT on 03787e5: a write that waited for room blocked another thread's). It is set in one step, and only if no
    write is there: one that another thread set after unbuffered() looked stays, and None is returned, so this write
    is not checked (GPT on f1960e4: it was overwritten). One set after this one takes its place, unchecked. Once
    quiet() has run it checks no thread's write, so set back on `raw` by anyone it is io.FileIO's own write."""
    write, ident = io.FileIO.write, threading.get_ident
    owners = [ident()]  # emptied by quiet()
    def checked(data):
        taken = write(raw,data)
        if ident() not in owners:
            return taken
        view = memoryview(data).cast("B")
        done, size = taken or 0, view.nbytes
        while taken and done<size:
            taken = write(raw,view[done:])
            done += taken or 0
        if done<size:
            raise BlockingIOError(errno.EAGAIN,"the descriptor took %d of %d bytes" % (done,size),done)
        return done
    checked.owners = owners
    return checked if vars(raw).setdefault("write",checked) is checked else None


def quiet(raw, checked):
    """Stop loud()'s write, `checked`, checking, and take it off `raw` if it is still there. A write that someone else
    set there is left alone, untouched: its owner can take it off at any moment (Codex on b1bac19: it was taken out
    and put back, so one its owner took off meanwhile came back). While it is loud()'s, it is taken out of the
    instance's attributes in one step, and what was taken is put back unless it is loud()'s, and only if no write has
    been set since: so a write that another thread sets in the instant after the look stays, the latest one if there
    were two (GPT on ee3ce15: a write set between a check and a delete was deleted). Python has no step that takes an
    attribute out only if it is a given one, so that write is missing for that instant (another thread's write made
    then reaches io.FileIO.write itself) and comes back even if its owner took it off within it."""
    checked.owners.clear()
    try:
        found = vars(raw)
        if found.get("write") is checked:
            taken = found.pop("write",checked)  # checked: nothing to put back. None may be another thread's write
            if taken is not checked:
                found.setdefault("write",taken)
    except Exception:
        pass


if __name__=="__main__":
    # The interpreter writes a refusal's message to stderr after main() has returned, and runs atexit after that and
    # before its final flush: so stderr, which holds that message, is flushed there. stdout is flushed in the finally,
    # and in atexit again after stderr (atexit runs last what was registered first): two objects can hold one buffer
    # (sys.stderr.buffer set as sys.stdout), and taking out a failed sys.stderr left the message in sys.stdout.
    atexit.register(flushable,"stdout")
    atexit.register(flushable,"stderr")
    if sys.stdout is not None and sys.stdout is sys.__stdout__:  # not a launcher's own stream
        try:  # the report's bytes are the same everywhere: Windows ends its line in "\r\n" otherwise
            sys.stdout.reconfigure(newline="\n")
        except (OSError, ValueError, AttributeError):  # one that cannot be written is main()'s to tell
            pass
    try:
        status = main(sys.argv[1:],sys.stdin,sys.stdout)
        if LOST is not None and sys.stderr is not None:
            try:  # one line, the exit status still the result; a stderr that cannot take it either is taken out
                print("review_evidence: the report was not written (%s); the exit status is the result" % LOST,
                      file=sys.stderr)
            except (OSError, ValueError, TypeError):
                flushable("stderr")
    finally:  # on every exit, refusals included
        flushable("stdout")
    sys.exit(status)
