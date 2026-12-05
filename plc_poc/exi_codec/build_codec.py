"""Build the bundled offline EXI helper with GCC/MinGW; no network needed.

Run with the MSYS2 UCRT64 bin directory on PATH. The helper is deliberately a
subprocess: malformed traffic cannot crash the live capture/GUI process.
"""
import argparse
import concurrent.futures
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
VENDOR = HERE / 'vendor'
sys.path.insert(0, str(VENDOR / 'expy'))
from codegen.parser import parse_header
from codegen.emitter import emit_get_json, emit_get_doc

SCHEMAS = {'SAP': ('app_handshake', 'appHand', 'appHand_Datatypes.h', 'appHand_Decoder.h', 'appHand_Encoder.h'),
           'ISO2': ('iso_2', 'iso2', 'iso2_msgDefDatatypes.h', 'iso2_msgDefDecoder.h', 'iso2_msgDefEncoder.h'),
           'DIN': ('din', 'din', 'din_msgDefDatatypes.h', 'din_msgDefDecoder.h', 'din_msgDefEncoder.h')}

def generate(namespace, spec, build):
    folder, prefix, header, decoder, encoder = spec
    text = (VENDOR / 'libcbv2g/include/cbv2g' / folder / header).read_text()
    structs = parse_header(text)
    enums = {}
    for body, name in re.findall(r'typedef\s+enum\s*\{(.*?)\}\s*(\w+)\s*;', text, re.S):
        enums[name] = [(n, int(v)) for n, v in re.findall(r'(\w+)\s*=\s*(\d+)', body)]
    out = ['#include "codec.hpp"\n', f'#include <cbv2g/{folder}/{decoder}>\n#include <cbv2g/{folder}/{encoder}>\n', f'namespace {namespace} {{\n']
    for name, entries in enums.items():
        out.append(f'std::string label_{name}(int value) {{ switch(value) {{')
        for label, value in entries:
            short = label.removeprefix(name + '_')
            out.append(f'case {value}: return "{short}";')
        out.append('default:return "Unknown("+std::to_string(value)+")";}}\n')
    for struct in structs:
        short = struct.name.split('_', 1)[1]
        out.append(f'json getJson_{short}(const struct {struct.name}&);\nstruct {struct.name} getDoc_{short}(const json&);\n')
    for struct in structs:
        emitted = emit_get_json(struct)
        for field in struct.fields:
            if field.kind == 'scalar' and field.c_type in enums:
                emitted = re.sub(r'(outJson\["'+field.name+r'"\] = ([^;]+);)',
                                 lambda m: m[1]+f'\n    outJson["{field.name}_name"] = label_{field.c_type}({m[2]});', emitted)
        out.extend([emitted, emit_get_doc(struct)])
    out.append(f'''json decode(std::vector<uint8_t>& bytes) {{
        auto document = std::make_unique<{prefix}_exiDocument>();
        init_{prefix}_exiDocument(document.get());
        exi_bitstream_t stream;
        exi_bitstream_init(&stream, bytes.data(), bytes.size(), 0, nullptr);
        int rc = decode_{prefix}_exiDocument(&stream, document.get());
        if (rc) throw std::runtime_error("EXI decode error " + std::to_string(rc));
        size_t used = exi_bitstream_get_length(&stream);
        if (used != bytes.size()) throw std::runtime_error("Trailing bytes after EXI document");
        return json{{{{"ok",true}},{{"namespace","{namespace}"}},{{"consumed_bytes",used}},{{"document",getJson_exiDocument(*document)}}}};
    }}
    json encode(const json& input) {{
        auto document=std::make_unique<{prefix}_exiDocument>(getDoc_exiDocument(input));
        std::vector<uint8_t> bytes(131072,0);
        exi_bitstream_t stream;
        exi_bitstream_init(&stream,bytes.data(),bytes.size(),0,nullptr);
        int rc=encode_{prefix}_exiDocument(&stream,document.get());
        if(rc) throw std::runtime_error("EXI encode error "+std::to_string(rc));
        bytes.resize(exi_bitstream_get_length(&stream));
        return json{{{{"ok",true}},{{"hex",hex(bytes)}}}};
    }}
    }}
    ''')
    output = build / f'{namespace}.cpp'
    output.write_text(''.join(out))
    return output

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cc', default='gcc')
    ap.add_argument('--cxx', default='g++')
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--output', type=Path, default=HERE / 'hlc_exi.exe')
    args = ap.parse_args()
    build = HERE / 'build'
    build.mkdir(exist_ok=True)
    includes = [f'-I{HERE}', f'-I{VENDOR / "libcbv2g/include"}', f'-I{VENDOR / "expy"}', f'-I{VENDOR / "nlohmann"}']
    sources = [*sorted((VENDOR / 'libcbv2g/lib/cbv2g').glob('*/*.c')),
               VENDOR/'expy/common.cpp', HERE/'main.cpp']
    sources += [generate(name,spec,build) for name,spec in SCHEMAS.items()]
    def compile_source(item):
        index, source = item
        target=build/f'{index}_{source.stem}.o'
        flags = ['-std=c++17','-Wno-terminate'] if source.suffix=='.cpp' else ['-std=c99']
        subprocess.run([args.cxx if source.suffix=='.cpp' else args.cc, '-O2', *flags, *includes, '-c', str(source), '-o', str(target)],check=True)
        return target
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        objects=list(pool.map(compile_source,enumerate(sources)))
    subprocess.run([args.cxx,'-static','-Wl,--stack,8388608','-o',str(args.output), *map(str,objects)],check=True)
    print(args.output)

if __name__=='__main__': main()
