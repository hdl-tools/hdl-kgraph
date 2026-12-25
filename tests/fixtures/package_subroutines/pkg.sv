// Subroutines that use the variables of their package (#704).
package base_pk;
  logic z;
  function automatic logic get_z();
    return z;
  endfunction
endpackage

package pk;
  import base_pk::*;
  localparam K = 1'b1;
  logic v, w;
  function automatic logic get_v();
    return v & K;
  endfunction
  function automatic logic get_both();
    return get_v() ^ get_z();
  endfunction
  function automatic logic own(input logic w);
    logic v;
    v = ~w;
    return v;
  endfunction
  task put_w(input logic x);
    w <= x;
  endtask
endpackage
