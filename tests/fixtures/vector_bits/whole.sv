// #632: each module has a crossing from `ca` to `cb`, by a bit that a reading
// of the selects word by word would get wrong.

module w_pick #(parameter K = 0) (input logic ck, input logic [1:0] x, output logic q);
  always_ff @(posedge ck) q <= x[K];
endmodule

module w_wide (input logic ck, input logic signed [4:0] x, output logic q);
  always_ff @(posedge ck) q <= x[4];
endmodule

module w_mirror (input logic ck, input logic [4:5] x, output logic q);
  always_ff @(posedge ck) q <= x[4];
endmodule

module w_ff (input logic ck, d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule

module w_src (input logic ck, d);
  logic r;
  always_ff @(posedge ck) r <= d;
endmodule

module w_and (input logic ck, x, input logic [1:0] v, output logic q);
  logic t;
  assign t = x & v[0];
  always_ff @(posedge ck) q <= t;
endmodule

module w_pairs (input logic ck, input logic [1:0][1:0] x, output logic q);
  always_ff @(posedge ck) q <= ^x[1];
endmodule

package w_pk;
  localparam K = 0;
endpackage

module w_plain (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[1];
endmodule

module w_whole (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= ^v;
endmodule

module w_run_time_index (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[i[0]];
endmodule

module w_run_time_target (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[i[0]] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[0];
endmodule

module w_two_bits (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[1] ^ v[0];
endmodule

module w_procedural_loop (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) for (int k = 0; k < 2; k++) p <= v[k];
endmodule

module w_loop_shadows (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  localparam k = 0;
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) for (int k = 0; k < 2; k++) p <= v[k];
endmodule

module w_genvar_shadows (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  localparam g = 0;
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  for (genvar g = 1; g < 2; g++) begin : l
    always_ff @(posedge cb) p <= v[g];
  end
endmodule

module w_genvar_localparam (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  for (genvar g = 1; g < 2; g++) begin : l
    localparam k = g;
    always_ff @(posedge cb) p <= v[k];
  end
endmodule

module w_block_localparam (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  localparam k = 0;
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) begin
    localparam k = 1;
    p <= v[k];
  end
endmodule

module w_package_shadowed (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  import w_pk::*;
  localparam K = 1;
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[K];
endmodule

module w_overridden (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  w_pick #(.K(1)) u (.ck(cb), .x(v), .q(p));
endmodule

// The sum has one bit: 0.
module w_sum_of_one_bit (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[2:1] <= {d, e};
  always_ff @(posedge cb) p <= v[1'b1 + 1'b1];
endmodule

module w_sized_localparam (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  localparam A = 1'b1;
  logic [2:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[2:1] <= {d, e};
  always_ff @(posedge cb) p <= v[A + A];
endmodule

module w_remainder (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:-1] v;
  always_ff @(posedge ca) v[-1] <= d;
  always_ff @(posedge cb) v[1:0] <= {d, e};
  always_ff @(posedge cb) p <= v[-3 % 2];
endmodule

module w_union (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  union packed {logic a; logic b;} v;
  always_ff @(posedge ca) v.a <= d;
  always_ff @(posedge cb) v.b <= e;
  always_ff @(posedge cb) p <= v.b;
endmodule

module w_union_in_struct (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  typedef union packed {logic a; logic b;} t_t;
  struct packed {t_t u; logic c;} v;
  always_ff @(posedge ca) v.u.a <= d;
  always_ff @(posedge cb) v.u.b <= e;
  always_ff @(posedge cb) p <= v.u.b;
endmodule

// `x[4]` is the sign, `v[2]`.
module w_sign_extended (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic signed [3:0] v;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) {v[3], v[1:0]} <= {d, e, d};
  w_wide u (.ck(cb), .x(v[2:0]), .q(p));
endmodule

module w_mirrored_part (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) {v[3], v[1:0]} <= {d, e, d};
  w_mirror u (.ck(cb), .x(v[2:1]), .q(p));
endmodule

module w_reversed_array (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  w_ff u [0:1] (.ck(cb), .d(v), .q(w[1:0]));
endmodule

module w_condition (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v, t;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_comb begin
    t = 0;
    if (v[1]) t[0] = v[0];
  end
  always_ff @(posedge cb) p <= t[0];
endmodule

module w_local_variable (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v, t;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_comb begin
    logic x;
    t[1] = v[0];
    x = v[1];
    t[0] = x;
  end
  always_ff @(posedge cb) p <= t[0];
endmodule

module w_function (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  function automatic logic f(input logic z);
    return v[1] & z;
  endfunction
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= f(v[0]);
endmodule

module w_task (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  task t(output logic z);
    z = d;
  endtask
  always_ff @(posedge ca) t(v[1]);
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge cb) p <= v[1];
endmodule

// `x[1]` is `v[3:2]`.
module w_other_dimensions (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) {v[3], v[1:0]} <= {d, e, d};
  w_pairs u (.ck(cb), .x(v), .q(p));
endmodule

// With no defines `v[0]` is `x[4]`, the left one of both.
module w_two_declarations (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
`ifdef X
  logic [1:0] v;
`else
  logic [0:1] v;
`endif
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  w_mirror u (.ck(cb), .x(v), .q(p));
endmodule

module w_gate (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v, x;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  buf (x[0], v[i]);
  xor (x[1], v[1], v[0]);
  always_ff @(posedge cb) q <= x[0];
endmodule
