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

// #664: the bit that is read is a copy of the one of `ca`.
package w_types;
  typedef struct packed { logic b, a; } pair;
  typedef union packed { logic b; logic a; } either;
endpackage

module w_struct_in (input logic ck, input w_types::pair x, output logic q);
  always_ff @(posedge ck) q <= x.a;
endmodule

module w_union_in (input logic ck, input w_types::either x, output logic q);
  always_ff @(posedge ck) q <= x.a;
endmodule

module w_struct_out (input logic ca, cb, d, e, output w_types::pair x);
  always_ff @(posedge ca) x.a <= d;
  always_ff @(posedge cb) x.b <= e;
endmodule

module w_cut #(parameter W = 1) (input logic ck, input logic [W-1:0] a, input logic b, output logic q);
  logic [2:0] x;
  assign x = {a, b};
  always_ff @(posedge ck) q <= x[1];
endmodule

module w_concat (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  assign x = {a_q, b_q};
  always_ff @(posedge cb) p <= x[1];
endmodule

module w_nested_concat (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [4:2] x;
  assign x = {~b_q, {1'b0, ~{a_q}}};
  always_ff @(posedge cb) p <= x[2];
endmodule

module w_concat_target (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic x, y;
  assign {y, x} = v;
  always_ff @(posedge cb) p <= y;
endmodule

module w_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [0:1] x;
  logic [7:6] y;
  assign x = v;
  assign y = x;
  always_ff @(posedge cb) p <= y[7];
endmodule

module w_inverted_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x, y;
  assign x = ~v;
  always_comb y = ~x;
  always_ff @(posedge cb) p <= y[1];
endmodule

module w_part_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [0:3] x;
  logic [7:4] y;
  assign x[1:2] = v;
  assign y[7:6] = x[1:2];
  always_ff @(posedge cb) p <= y[7];
endmodule

module w_loop_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  for (genvar g = 0; g < 2; g++) begin : gg
    assign x[g] = v[1-g];
  end
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_two_dimensions (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0][1:0] x;
  logic [3:0] y;
  assign x = {v, 1'b0, v[0]};
  assign y = x;
  always_ff @(posedge cb) p <= y[3];
endmodule

module w_struct_input (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  w_types::pair s;
  always_ff @(posedge ca) s.a <= d;
  always_ff @(posedge cb) s.b <= e;
  w_struct_in u (.ck(cb), .x(s), .q(p));
endmodule

module w_struct_output (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  w_types::pair s;
  w_struct_out u (.ca(ca), .cb(cb), .d(d), .e(e), .x(s));
  always_ff @(posedge cb) p <= s.a;
endmodule

module w_union_input (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  w_types::either s;
  always_ff @(posedge ca) s.b <= d;
  always_ff @(posedge cb) s.a <= e;
  w_union_in u (.ck(cb), .x(s), .q(p));
endmodule

// #664: no copy bit by bit, although it may look like one.
module w_copy_sign_extended (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic signed [1:0] v;
  logic signed [3:0] x;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  assign x = v;
  always_ff @(posedge cb) p <= x[3];
endmodule

module w_copy_of_two_widths (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  assign x[1] = a_q;
  assign x[0] = a_q;
  w_cut #(1) u0 (.ck(cb), .a(x[0]), .b(b_q), .q(p));
  w_cut #(2) u1 (.ck(cb), .a(x), .b(b_q), .q(q));
endmodule

module w_replicated (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [3:0] x;
  assign x = {2{a_q, b_q}};
  always_ff @(posedge cb) p <= x[3];
endmodule

module w_streamed (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  assign x = {<<{v}};
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_logical_not (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  assign x = !v;
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_logical_not_comb (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  always_comb x = !v;
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_operator (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  assign x = {v[0], v[0] ^ v[1]};
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_two_drivers (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  wire [1:0] x;
  assign x = v, x[0] = v[1] & d;
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_two_copies (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  wire [1:0] x;
  assign x = v, x[0] = v[1];
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_overwritten (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  always_comb begin
    x = v;
    if (d) x[0] = v[1];
  end
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_concat_comb (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  always_comb x = {a_q, b_q};
  always_ff @(posedge cb) p <= x[1];
endmodule

module w_part_overwritten (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  always_comb begin
    x = v;
    x[0] = v[1];
  end
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_copied_by_a_loop (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  logic [1:0] x;
  always_comb begin
    x = v;
    for (int k = 0; k < 2; k++) x[k] = v[1-k];
  end
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_copy_of_a_local (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  always_comb begin
    logic a_q;
    a_q = b_q;
    x = {a_q, 1'b0};
  end
  logic [1:0] y;
  always_comb begin
    logic t;
    t = a_q;
    y = {t, b_q};
  end
  always_ff @(posedge cb) p <= y[1];
endmodule

module w_compound (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  always_comb begin
    x = {b_q, b_q};
    x |= {b_q, a_q};
  end
  always_ff @(posedge cb) p <= x[0];
endmodule

module w_split (input logic ck, input logic [1:0] x, output logic q);
  always_ff @(posedge ck) q <= x[1];
endmodule

module w_made (input logic ca, cb, d, e, output logic [1:0] x);
  always_ff @(posedge ca) x[1] <= d;
  always_ff @(posedge cb) x[0] <= e;
endmodule

module w_one (input logic ck, x, output logic q);
  always_ff @(posedge ck) q <= x;
endmodule

module w_concat_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_split u (.ck(cb), .x({a_q, b_q}), .q(q));
endmodule

module w_concat_port_twice (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_split u0 (.ck(cb), .x({b_q, a_q}), .q(q));
  w_split u1 (.ck(cb), .x({a_q, b_q}), .q(p));
endmodule

module w_concat_output (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic y, z;
  w_made u (.x({y, z}), .*);
  always_ff @(posedge cb) p <= y;
endmodule

module w_concat_narrow_output (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic y;
  w_made u (.x({y}), .*);
  always_ff @(posedge cb) p <= y;
endmodule

module w_concat_wide_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_split u (.ck(cb), .x({b_q, a_q, b_q}), .q(q));
endmodule

module w_concat_port_operator (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_split u (.ck(cb), .x({b_q, a_q} + 2'b1), .q(q));
endmodule

module w_concat_port_replicated (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_split u (.ck(cb), .x({2{a_q}}), .q(q));
endmodule

module w_concat_port_array (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  w_one u [1:0] (.ck(cb), .x({b_q, a_q}), .q({p, q}));
endmodule

module w_concat_port_loop (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[1] <= d;
  always_ff @(posedge cb) v[0] <= e;
  localparam g = 0;
  logic [1:0] r;
  for (genvar g = 0; g < 2; g++) begin : l
    w_split u (.ck(cb), .x({v[g], v[0]}), .q(r[g]));
  end
endmodule

module w_half_loops (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  always_ff @(posedge cb) p <= v[1];
endmodule

module w_loop_reader (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  for (genvar g = 1; g < 3; g++) begin : r
    always_ff @(posedge cb) w[g] <= v[g];
  end
endmodule

module w_loop_logic (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  logic [3:0] x;
  for (genvar g = 0; g < 4; g++) begin : r
    always_comb if (d) x[g] = v[3-g]; else x[g] = 1'b0;
  end
  always_ff @(posedge cb) p <= x[2];
endmodule

module w_loop_local (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  for (genvar g = 2; g < 4; g++) begin : r
    always_ff @(posedge cb) begin
      automatic int g = i;
      w[g] <= v[g];
    end
  end
endmodule

module w_loop_inside (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  for (genvar g = 2; g < 3; g++) begin : r
    always_ff @(posedge cb) for (int k = 0; k < 2; k++) w[g-k] <= v[g-k];
  end
endmodule
