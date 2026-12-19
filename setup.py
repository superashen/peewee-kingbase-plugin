"""Build metadata for the standalone Peewee KingbaseES package."""

from pathlib import Path

from setuptools import find_packages, setup


setup(
    name='peewee-kingbase',
    version='0.1.0.dev0',
    description='KingbaseES compatibility-mode adapters for Peewee 4.2.6',
    long_description=Path(__file__).with_name('README.md').read_text(
        encoding='utf-8'),
    long_description_content_type='text/markdown',
    license_files=['LICENSE'],
    python_requires='>=3.8',
    packages=find_packages(include=('peewee_kingbase', 'peewee_kingbase.*')),
    install_requires=['peewee==4.2.6'],
    extras_require={'async': ['greenlet']},
)
