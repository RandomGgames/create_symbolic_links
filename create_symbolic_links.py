import logging
import os
import pathlib
import socket
import subprocess
import sys
import time
import toml
import traceback
import typing
from datetime import datetime

logger = logging.getLogger(__name__)

"""
Create symbolic links

A Python script that creates symbolic links to files and folders.
"""

__version__ = "1.1.0"  # Major.Minor.Patch


def read_toml(file_path: typing.Union[str, pathlib.Path]) -> dict:
    """
    Read configuration settings from the TOML file.
    """
    file_path = pathlib.Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f'File not found: "{file_path}"')
    config = toml.load(file_path)
    return config


def prompt_yes_no(question: str, default: bool = False) -> bool:
    """
    Prompt the user with a yes/no question.
    """
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        choice = input(question + suffix).strip().lower()
        if not choice:
            return default
        if choice in {"y", "yes"}:
            return True
        if choice in {"n", "no"}:
            return False
        print("Please enter y or n.")


def is_same_symlink(link_path: pathlib.Path, expected_target: pathlib.Path) -> bool:
    """
    Returns True if link_path is a symlink or NTFS junction that resolves
    to expected_target.
    """
    try:
        link_path = pathlib.Path(link_path)
        expected_target = pathlib.Path(expected_target).resolve(strict=True)

        if not link_path.exists():
            return False

        resolved = link_path.resolve(strict=True)

        return os.path.samefile(resolved, expected_target)

    except (OSError, FileNotFoundError):
        return False


def create_symlink(
    source: pathlib.Path,
    target: pathlib.Path,
    link_type: typing.Optional[str] = None,
) -> None:
    source = pathlib.Path(source).resolve(strict=True)
    target = pathlib.Path(target).absolute()

    if link_type is None:
        link_type = "dir" if source.is_dir() else "file"

    if sys.platform == "win32":
        try:
            target.symlink_to(source, target_is_directory=(link_type == "dir"))
            logger.info(f'Created symlink: "{target}" -> "{source}"')
            return

        except OSError as e:
            if e.winerror != 1314:
                raise

            logger.warning("Symlink privilege denied; falling back to NTFS junction.")

            if link_type != "dir":
                raise RuntimeError("NTFS junctions only support directories")

            subprocess.check_call([
                "cmd", "/c", "mklink", "/J",
                str(target),
                str(source)
            ])

            logger.info(f'Created junction: "{target}" -> "{source}"')
            return

    target.symlink_to(source)
    logger.info(f'Created symlink: "{target}" -> "{source}"')


def main() -> None:
    symlinks = config.get("symlinks", [])

    if not symlinks:
        logger.warning("No symlinks defined in config.")
        return

    for entry in symlinks:
        try:
            source = pathlib.Path(entry["source"]).resolve(strict=True)
        except FileNotFoundError:
            logger.error(f'Source does not exist: "{entry["source"]}"')
            continue

        if not source.exists():
            logger.error(f'Source does not exist: "{source}"')
            continue

        targets = entry.get("targets")
        if not isinstance(targets, list):
            logger.error(f'Entry must define "targets" as a list: {entry}')
            continue

        link_type = entry.get("type")

        for target_str in targets:
            try:
                target = pathlib.Path(target_str).absolute()
                parent = target.parent

                # Ensure parent directory exists
                if not parent.exists():
                    if prompt_yes_no(
                        f'Parent directory "{parent}" does not exist. Create it?',
                        default=False
                    ):
                        parent.mkdir(parents=True, exist_ok=True)
                        logger.info(f'Created directory: "{parent}"')
                    else:
                        logger.warning(
                            f'Skipped target "{target}" (missing parent directory)'
                        )
                        continue

                # Target already exists
                if target.exists():
                    # Correct symlink / junction already in place
                    if is_same_symlink(target, source):
                        logger.info(
                            f'Skipping existing correct link: "{target}" -> "{source}"'
                        )
                        continue

                    logger.warning(
                        f'Existing path conflicts with desired link: "{target}"'
                    )

                    # Ask whether to overwrite
                    if not prompt_yes_no(
                        f'Overwrite existing path "{target}"?',
                        default=False
                    ):
                        logger.info(f'Skipped target: "{target}"')
                        continue

                    # Remove existing path
                    if target.is_dir():
                        try:
                            if target.is_symlink():
                                target.unlink()
                            elif target.is_dir():
                                target.rmdir()
                            else:
                                target.unlink()
                        except OSError:
                            logger.error(f'Cannot remove existing path: "{target}"')
                            continue
                    else:
                        target.unlink()

                    logger.info(f'Removed existing path: "{target}"')

                # Create symlink / junction
                create_symlink(
                    source=source,
                    target=target,
                    link_type=link_type,
                )

            except Exception:
                logger.error(
                    f'Failed processing target "{target_str}" for source "{source}"',
                    exc_info=True
                )


def format_duration_long(duration_seconds: float) -> str:
    """
    Format duration in a human-friendly way, showing only the two largest non-zero units.
    For durations >= 1s, do not show microseconds or nanoseconds.
    For durations >= 1m, do not show milliseconds.
    """
    ns = int(duration_seconds * 1_000_000_000)
    units = [
        ('y', 365 * 24 * 60 * 60 * 1_000_000_000),
        ('mo', 30 * 24 * 60 * 60 * 1_000_000_000),
        ('d', 24 * 60 * 60 * 1_000_000_000),
        ('h', 60 * 60 * 1_000_000_000),
        ('m', 60 * 1_000_000_000),
        ('s', 1_000_000_000),
        ('ms', 1_000_000),
        ('us', 1_000),
        ('ns', 1),
    ]
    parts = []
    for name, factor in units:
        value, ns = divmod(ns, factor)
        if value:
            parts.append(f'{value}{name}')
        if len(parts) == 2:
            break
    if not parts:
        return "0s"
    return "".join(parts)


def enforce_max_folder_size(log_dir: pathlib.Path, max_bytes: int) -> None:
    """
    Enforce a maximum total size for all logs in the folder.
    Deletes oldest logs until below limit.
    """
    if max_bytes is None:
        return

    files = sorted(
        [f for f in log_dir.glob("*.log*") if f.is_file()],
        key=lambda f: f.stat().st_mtime
    )

    total_size = sum(f.stat().st_size for f in files)

    while total_size > max_bytes and files:
        oldest = files.pop(0)
        try:
            size = oldest.stat().st_size
            oldest.unlink()
            logger.debug(f'Deleted "{oldest}"')
            total_size -= size
        except Exception:
            logger.error(f'Failed to delete "{oldest}"', exc_info=True)
            continue


def setup_logging(
        logger: logging.Logger,
        log_file_path: typing.Union[str, pathlib.Path],
        max_folder_size_bytes: typing.Union[int, None] = None,
        console_logging_level: int = logging.DEBUG,
        file_logging_level: int = logging.DEBUG,
        log_message_format: str = "%(asctime)s.%(msecs)03d %(levelname)s [%(funcName)s]: %(message)s",
        date_format: str = "%Y-%m-%d %H:%M:%S"
) -> None:

    log_file_path = pathlib.Path(log_file_path)
    log_dir = log_file_path.parent
    log_dir.mkdir(parents=True, exist_ok=True)

    logger.handlers.clear()
    logger.setLevel(file_logging_level)

    formatter = logging.Formatter(log_message_format, datefmt=date_format)

    # File Handler
    file_handler = logging.FileHandler(log_file_path, encoding="utf-8")
    file_handler.setLevel(file_logging_level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Console Handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(console_logging_level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    if max_folder_size_bytes is not None:
        enforce_max_folder_size(log_dir, max_folder_size_bytes)


def load_config(file_path: typing.Union[str, pathlib.Path]) -> dict:
    file_path = pathlib.Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f'File not found: "{file_path}"')
    config = read_toml(file_path)
    return config


if __name__ == "__main__":
    error = 0
    try:
        script_name = pathlib.Path(__file__).stem
        config_path = pathlib.Path(f'{script_name}_config.toml')
        # config_path = pathlib.Path("config.toml")
        config = load_config(config_path)

        logging_config = config.get("logging", {})
        console_logging_level = getattr(logging, logging_config.get("console_logging_level", "INFO").upper(), logging.DEBUG)
        file_logging_level = getattr(logging, logging_config.get("file_logging_level", "INFO").upper(), logging.DEBUG)
        log_message_format = logging_config.get("log_message_format", "%(asctime)s.%(msecs)03d %(levelname)s [%(funcName)s]: %(message)s")
        logs_folder_name = logging_config.get("logs_folder_name", "logs")
        max_folder_size_bytes = logging_config.get("max_folder_size", None)

        pc_name = socket.gethostname()
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        log_dir = pathlib.Path(logs_folder_name) / script_name
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file_name = f'{timestamp}_{script_name}_{pc_name}.log'
        log_file_path = log_dir / log_file_name

        setup_logging(
            logger,
            log_file_path,
            max_folder_size_bytes=max_folder_size_bytes,
            console_logging_level=console_logging_level,
            file_logging_level=file_logging_level,
            log_message_format=log_message_format
        )
        start_time = time.perf_counter_ns()
        logger.info(f'Script: "{script_name}" | Version: {__version__} | Host: "{pc_name}"')
        main()
        end_time = time.perf_counter_ns()
        duration = end_time - start_time
        duration = format_duration_long(duration / 1e9)
        logger.info(f'Execution completed in {duration}.')
    except KeyboardInterrupt:
        logger.warning("Operation interrupted by user.")
        error = 130
    except Exception as e:
        logger.warning(f'A fatal error has occurred: {repr(e)}\n{traceback.format_exc()}')
        error = 1
        input("Press Enter to exit...")
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers.clear()
        sys.exit(error)
