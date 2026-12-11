# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Setup script for Record-and-Run CLI application

This allows installing the CLI as a command-line tool.

Install with:
    pip install -e .

Then use:
    recordandrun --help
"""

from setuptools import setup, find_packages

setup(
    name="recordandrun-cli",
    version="1.0.0",
    description="Record-and-Run - AI-Powered UI Automation CLI",
    author="Record-and-Run Team",
    py_modules=["cli"],
    install_requires=[
        "click>=8.0.0",
        "rich>=12.0.0",
        "pynput>=1.7.0",
        "pillow>=9.0.0",
        "opencv-python>=4.5.0",
        "mss>=6.1.0",
        "pyyaml>=6.0",
        "azure-identity>=1.12.0",
        "litellm>=1.0.0",
    ],
    entry_points={
        "console_scripts": [
            "recordandrun=cli:main",
        ],
    },
    python_requires=">=3.8",
)
