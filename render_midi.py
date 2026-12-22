"""Render a piano score MIDI as an expressive performance with PianistTransformer."""

import argparse
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


TRANSFORMER_DIR = Path(__file__).resolve().parent / "PianistTransformer"


def render(args, output):
    import torch
    from miditoolkit import MidiFile

    sys.path.insert(0, str(TRANSFORMER_DIR))
    from src.model.generate import batch_performance_render, map_midi
    from src.model.pianoformer import PianoT5Gemma

    score = MidiFile(str(args.input))
    if not any(track.notes for track in score.instruments if not track.is_drum):
        raise ValueError("The MIDI file contains no pitched notes")

    device = args.device
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA is unavailable. Use --device cpu or --device auto")

    model = PianoT5Gemma.from_pretrained(
        TRANSFORMER_DIR / "models" / "sft", torch_dtype=torch.bfloat16, local_files_only=True
    ).to(device).eval()
    if args.seed is not None:
        torch.manual_seed(args.seed)
    print(f"Rendering {args.input.name} on {device}", flush=True)
    with torch.inference_mode():
        performances, _ = batch_performance_render(
            model, [score], device=device, temperature=args.temperature,
            top_p=args.top_p, pedal_offset=args.pedal_offset,
        )
    performance = map_midi(score, performances[0], max_tempo=args.max_tempo)
    # Finish writing the MIDI before replacing any previous render.
    with TemporaryDirectory(dir=output.parent) as folder:
        pending = Path(folder) / "performance.mid"
        performance.dump(str(pending))
        pending.replace(output)


def add_model_options(parser):
    parser.add_argument("--temperature", type=float, default=1.0,
                        help="sampling temperature, higher gives more variation (default: 1.0)")
    parser.add_argument("--top-p", type=float, default=0.95,
                        help="sampling probability cutoff, 0 < p <= 1 (default: 0.95)")
    parser.add_argument("--max-tempo", type=int, default=300,
                        help="maximum generated tempo in BPM (default: 300)")
    parser.add_argument("--pedal-offset", type=float, default=0.0,
                        help="pedal timing adjustment, -1 earlier to +1 later (default: 0)")
    parser.add_argument("--seed", type=int,
                        help="random seed for repeatable sampling on the same device")


def validate_model_options(args):
    if not math.isfinite(args.temperature) or args.temperature <= 0:
        raise ValueError("Temperature must be a finite number greater than 0")
    if not 0 < args.top_p <= 1:
        raise ValueError("Top-p must be greater than 0 and at most 1")
    if args.max_tempo < 10:
        raise ValueError("Maximum generated tempo must be at least 10 BPM")
    if not -1 <= args.pedal_offset <= 1:
        raise ValueError("Pedal timing offset must be between -1 and 1")
    if args.seed is not None and not -(2**63) <= args.seed < 2**64:
        raise ValueError("Random seed is outside the range accepted by PyTorch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-i", "--input", type=Path, required=True, help="input piano MIDI filepath")
    parser.add_argument("-o", "--output", type=Path,
                        help="output filepath (default: <name>_rendered.mid beside the input)")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto",
                        help="compute device (default: CUDA if available, otherwise CPU)")
    add_model_options(parser)
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error(f"input file does not exist: {args.input}")
    output = args.output or args.input.with_name(f"{args.input.stem}_rendered.mid")
    if output.resolve() == args.input.resolve() or output.is_dir():
        parser.error("choose an output filepath distinct from the input file")
    try:
        validate_model_options(args)
    except ValueError as error:
        parser.error(str(error))

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        render(args, output)
    except ModuleNotFoundError as error:
        parser.exit(1, f"{error}. Run this file with PianistTransformer/.venv/bin/python.\n")
    except (OSError, EOFError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Render failed: {error or 'incomplete MIDI file'}\n")
    print(f"Saved {output.resolve()}")


if __name__ == "__main__":
    main()
