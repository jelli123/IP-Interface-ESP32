/*
 *  web_server.h - Dashboard and REST API.
 */
#pragma once

/**
 * Register all routes and start listening.
 *
 * HTTPS on port 443. Port 80 only points there, except while the provisioning
 * access point is up: then it serves the dashboard itself.
 */
void webServerBegin();
