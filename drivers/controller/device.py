"""Homey loads one device class from this folder; the implementation lives in lib/."""

from app.lib.PoolstationControllerDevice import PoolstationControllerDevice

homey_export = PoolstationControllerDevice
