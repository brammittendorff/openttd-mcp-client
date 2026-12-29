/** @file autolink.h Local automation link: JSON lines over loopback TCP, posted through the normal command path. */
#ifndef AUTOLINK_H
#define AUTOLINK_H

/** Handle pending automation requests. Called once per game loop from the main thread. */
void BridgeLoop();

/** Server password from the .env file, or empty. */
std::string BridgeServerPassword();

#endif /* AUTOLINK_H */
