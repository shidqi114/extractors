// Hous.id migration: let `extractor wordpress push` create real-estate listings.
// Paste into WP Admin -> Snippets (Code Snippets plugin) WITHOUT the opening <?php line,
// "Run snippet everywhere", Save and Activate. Deactivate it when the migration is done.
//
// 1. Show the real-estate listing type and its categories in the REST API.
add_filter('register_post_type_args', function ($args, $post_type) {
    if ($post_type === 'real-estate') {
        $args['show_in_rest'] = true;
        $args['rest_base'] = 'real-estate';
        $args['supports'] = array_unique(array_merge((array) ($args['supports'] ?? []), ['custom-fields', 'thumbnail']));
    }
    return $args;
}, 10, 2);

add_filter('register_taxonomy_args', function ($args, $taxonomy, $object_type) {
    if (in_array('real-estate', (array) $object_type, true)) {
        $args['show_in_rest'] = true;
    }
    return $args;
}, 10, 3);

// 2. Allow writing ONLY these listing fields, and only by users who may edit that listing.
add_action('init', function () {
    $keys = [
        'property_price_value', 'property_price_unit', 'property_price_prefix', 'property_price_postfix',
        'property_price_to_call', 'property_price_value_multiplication_unit',
        'property_size', 'property_land', 'property_rooms', 'property_bedrooms', 'property_bathrooms',
        'property_garage', 'property_identity', 'property_featured', 'property_address', 'property_country',
        'floors_plan_toggle', 'custom_gallery', 'gallery_image_type', 'gallery_images',
        'virtual_tour_type', 'toggle_custom_section', 'agent_information_options', 'property_agent_info',
        'hous_old_id',
    ];
    foreach ($keys as $key) {
        register_post_meta('real-estate', $key, [
            'type' => 'string',
            'single' => true,
            'show_in_rest' => true,
            'auth_callback' => function ($allowed, $meta_key, $post_id) {
                return current_user_can('edit_post', $post_id);
            },
        ]);
    }
}, 20);
