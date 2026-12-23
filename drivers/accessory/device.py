"""Homey loads one device class from this folder; the implementation lives in lib/."""

from app.lib.PoolstationAccessoryDevice import PoolstationAccessoryDevice

homey_export = PoolstationAccessoryDevice
