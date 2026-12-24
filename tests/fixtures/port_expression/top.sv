// One instance whose connections the tests of #520 edit: `a_q`, `r_q`, `v`,
// `s` and the net \a.q are launched by ca, `q` is captured by cb.
package sel_pkg;
  localparam int BIT = 1;
endpackage

module top import sel_pkg::*; (
    input logic ca, cb, d, en, rst_n,
    input logic [1:0] i,
    output logic q, q2);
  localparam int K = 2;
  typedef struct packed {logic a; logic [1:0] b;} rec_t;
  logic a_q, r_q, t, x, y;
  logic [3:0] v;
  logic \a.q ;
  rec_t s, w;
  function automatic logic through(input logic z);
    return z ^ a_q;
  endfunction
  always_ff @(posedge ca) begin
    a_q <= d;
    r_q <= d;
    v <= {v[2:0], d};
    \a.q <= d;
    s <= {d, d, d};
  end
  cap u (.cb(cb), .d(a_q), .q(q));
endmodule
