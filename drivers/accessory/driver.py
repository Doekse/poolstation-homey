"""Homey loads one driver class from this folder; the implementation lives in lib/."""

from app.lib.PoolstationAccessoryDriver import PoolstationAccessoryDriver

homey_export = PoolstationAccessoryDriver
