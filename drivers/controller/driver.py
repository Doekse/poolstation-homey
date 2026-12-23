"""Homey loads one driver class from this folder; the implementation lives in lib/."""

from app.lib.PoolstationControllerDriver import PoolstationControllerDriver

homey_export = PoolstationControllerDriver
