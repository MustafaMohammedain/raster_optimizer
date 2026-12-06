"""Entry point for ``python -m rasteropt`` (GUI, CLI, workers)."""
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 2 and args[0] in ("--worker", "--inspect", "--thumb", "--stats", "--vector", "--clipcheck", "--dryrun"):
        from . import worker
        fn = {"--worker": worker.run_worker, "--inspect": worker.run_inspect,
              "--thumb": worker.run_thumb, "--stats": worker.run_stats,
              "--vector": worker.run_vector, "--clipcheck": worker.run_clipcheck,
              "--dryrun": worker.run_dryrun}[args[0]]
        return fn(args[1])
    if args and args[0] == "--cli":
        from . import cli
        return cli.main(args[1:])
    from . import app
    return app.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
