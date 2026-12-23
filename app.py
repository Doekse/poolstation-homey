"""Homey app entry point. Delegates to PoolstationApp so the logic stays under lib/."""

from app.lib.PoolstationApp import PoolstationApp

homey_export = PoolstationApp
