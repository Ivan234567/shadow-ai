# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from setuptools import setup, find_packages

setup(
    name='RecordAndRun',
    version='1.0.0',
    packages=find_packages(),
    install_requires=[
        'numpy',
        'tqdm',
        'matplotlib',
        'opencv-python',
        'azure-identity',
        'litellm',
        'openai',
        'pillow',
        'pynput',
        'pyautogui',
        'mss',
        'pyyaml',
        'click',
        'rich',
    ],
)
