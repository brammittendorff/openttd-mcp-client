/** @file linkview.h The part of the local link that only looks. */
#ifndef LINKVIEW_H
#define LINKVIEW_H

#include "3rdparty/nlohmann/json.hpp"

/**
 * Answer a request that starts with "view_".
 * @param op Name of the request.
 * @param a The request itself.
 * @return The answer, or nothing when there is no such request.
 */
std::optional<nlohmann::json> LinkView(const std::string &op, const nlohmann::json &a);

#endif /* LINKVIEW_H */
