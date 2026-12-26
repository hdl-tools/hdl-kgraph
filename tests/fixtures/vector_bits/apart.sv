// #632: each bit is written and read on one clock. No crossing in this file.

module b_ff (input logic ck, d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule

module b_two (input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  always_ff @(posedge ca) q[0] <= d[0];
  always_ff @(posedge cb) q[1] <= d[1];
endmodule

module b_sync (input logic ck, rst_n, output logic o);
  logic [1:0] s;
  always_ff @(posedge ck or negedge rst_n) if (!rst_n) s <= 0; else s <= {s[0], 1'b1};
  assign o = s[1];
endmodule

module b_rst (input logic ck, rst_n, d, output logic q);
  always_ff @(posedge ck or negedge rst_n) if (!rst_n) q <= 0; else q <= d;
endmodule

module b_pick #(parameter K = 0) (input logic ck, input logic [0:1] x, output logic q);
  always_ff @(posedge ck) q <= x[K];
endmodule

module b_pass (input logic [0:1] d, output logic [1:0] q);
  assign q[0] = d[1];
  assign q[1] = d[0];
endmodule

module b_bits (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

module b_reads_by_assign (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  logic x, y;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  assign x = v[0];
  assign y = v[1] & e;
  always_ff @(posedge ca) q <= x;
  always_ff @(posedge cb) p <= y;
endmodule

module b_written_by_assign (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) b <= e;
  assign v[0] = a;
  assign v[1] = b;
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

module b_always_comb (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) b <= e;
  always_comb begin
    v[0] = a;
    v[1] = b;
  end
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

module b_instance_writes (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  b_ff u0 (.ck(ca), .d(d), .q(v[0]));
  b_ff u1 (.ck(cb), .d(e), .q(v[1]));
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

module b_instance_reads (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  b_ff u0 (.ck(ca), .d(v[0]), .q(q));
  b_ff u1 (.ck(cb), .d(v[1]), .q(p));
endmodule

module b_vector_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  b_two u (.ca(ca), .cb(cb), .d({d, e}), .q(v));
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

// `x[0]` is `v[1]`.
module b_mirrored_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  b_pick u (.ck(cb), .x(v), .q(p));
endmodule

module b_part_selects (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  always_ff @(posedge ca) v[1:0] <= {d, e};
  always_ff @(posedge cb) v[2 +: 2] <= {d, e};
  always_ff @(posedge ca) w[1:0] <= v[1 -: 2];
  always_ff @(posedge cb) p <= v[3];
endmodule

module b_struct (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  struct packed {logic a, b;} v;
  always_ff @(posedge ca) v.a <= d;
  always_ff @(posedge cb) v.b <= e;
  always_ff @(posedge ca) q <= v.a;
  always_ff @(posedge cb) p <= v.b;
endmodule

module b_words (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v [2];
  always_ff @(posedge ca) v[0] <= {d, e};
  always_ff @(posedge cb) v[1] <= {d, e};
  always_ff @(posedge ca) w[1:0] <= v[0];
  always_ff @(posedge cb) p <= v[1][1];
endmodule

module b_localparam (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  localparam A = 0, B = 1;
  logic [1:0] v;
  always_ff @(posedge ca) v[A] <= d;
  always_ff @(posedge cb) v[B] <= e;
  always_ff @(posedge ca) q <= v[A];
  always_ff @(posedge cb) p <= v[A + 1];
endmodule

module b_comment (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  always_ff @(posedge cb) p <= v[/* not 0 */ 1];
endmodule

module b_array (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  b_ff u [1:0] (.ck({cb, ca}), .d({e, d}), .q(v));
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

module b_loop (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] ck, v;
  assign ck = {cb, ca};
  for (genvar g = 0; g < 2; g++) begin : l
    b_ff u (.ck(ck[g]), .d(d), .q(v[g]));
    b_ff t (.ck(ck[g]), .d(v[g]), .q(w[g]));
  end
endmodule

module b_loop_process (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] ck, v;
  assign ck = {cb, ca};
  for (genvar g = 0; g < 2; g++) begin : l
    always_ff @(posedge ck[g]) v[g] <= d;
    always_ff @(posedge ck[g]) w[g] <= v[g];
  end
endmodule

module b_loop_part (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  b_two u0 (.ca(ca), .cb(ca), .d(i), .q(v[1:0]));
  b_two u1 (.ca(cb), .cb(cb), .d(i), .q(v[3:2]));
  for (genvar g = 1; g < 2; g++) begin : l
    b_two u2 (.ca(cb), .cb(cb), .d(v[g*2 +: 2]), .q(w[g*2 +: 2]));
  end
endmodule

module b_resets (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  b_sync r0 (.ck(ca), .rst_n(d), .o(v[0]));
  b_sync r1 (.ck(cb), .rst_n(d), .o(v[1]));
  b_rst c0 (.ck(ca), .rst_n(v[0]), .d(e), .q(q));
  b_rst c1 (.ck(cb), .rst_n(v[1]), .d(e), .q(p));
endmodule

module b_resets_in_place (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  b_sync r0 (.ck(ca), .rst_n(d), .o(v[0]));
  b_sync r1 (.ck(cb), .rst_n(d), .o(v[1]));
  always_ff @(posedge ca or negedge v[0]) if (!v[0]) q <= 0; else q <= e;
  always_ff @(posedge cb or negedge v[1]) if (!v[1]) p <= 0; else p <= e;
endmodule

// `x[k]` is `v[k + 2]`.
module b_part_through_a_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  logic [1:0] x;
  always_ff @(posedge ca) v[2] <= d;
  always_ff @(posedge cb) {v[3], v[1:0]} <= {d, e, d};
  b_pass u (.d(v[3:2]), .q(x));
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_declared_value (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v = 0;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  always_ff @(posedge ca) q <= v[0];
  always_ff @(posedge cb) p <= v[1];
endmodule

primitive b_flop (q, d, c);
  output q; reg q;
  input d, c;
  table
    // d c : q : q+
       0 r : ? : 0;
       1 r : ? : 1;
       ? f : ? : -;
       * ? : ? : -;
  endtable
endprimitive

module b_gates (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v, x;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  buf (x[0], v[0]);
  xor (x[1], v[1], v[1]);
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_primitives (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  wire [1:0] v;
  b_flop u0 (v[0], d, ca);
  b_flop u1 (v[1], e, cb);
  b_flop u2 (q, v[0], ca);
  b_flop u3 (p, v[1], cb);
endmodule

// #664: through a copy of parts side by side.
package b_pk;
  typedef struct packed { logic b, a; } pair;
endpackage

module b_struct_in (input logic ca, cb, input b_pk::pair x, output logic q, p);
  always_ff @(posedge ca) q <= x.a;
  always_ff @(posedge cb) p <= x.b;
endmodule

module b_struct_out (input logic ca, cb, d, e, output b_pk::pair x);
  always_ff @(posedge ca) x.a <= d;
  always_ff @(posedge cb) x.b <= e;
endmodule

module b_mirror #(parameter W = 1) (input logic [W-1:0] d, output logic [W-1:0] q);
  wire [W:1] x;
  assign x = d;
  assign q = ~x;
endmodule

module b_concat (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  assign x = {b_q, a_q};
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_nested_concat (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [4:2] x;
  assign x = {~b_q, {1'b0, ~{a_q}}};
  always_ff @(posedge ca) q <= x[2];
  always_ff @(posedge cb) p <= x[4];
endmodule

module b_concat_target (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic x, y;
  assign {y, x} = v;
  always_ff @(posedge ca) q <= x;
  always_ff @(posedge cb) p <= y;
endmodule

module b_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [0:1] x;
  logic [7:6] y;
  assign x = v;
  assign y = x;
  always_ff @(posedge ca) q <= y[6];
  always_ff @(posedge cb) p <= y[7];
endmodule

module b_inverted_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [1:0] x, y;
  assign x = ~v;
  always_comb y = ~x;
  always_ff @(posedge ca) q <= y[0];
  always_ff @(posedge cb) p <= y[1];
endmodule

module b_part_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [0:3] x;
  logic [7:4] y;
  assign x[1:2] = v;
  assign y[7:6] = x[1:2];
  always_ff @(posedge ca) q <= y[6];
  always_ff @(posedge cb) p <= y[7];
endmodule

module b_loop_copy (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [1:0] x;
  for (genvar g = 0; g < 2; g++) begin : gg
    assign x[g] = v[1-g];
  end
  always_ff @(posedge ca) q <= x[1];
  always_ff @(posedge cb) p <= x[0];
endmodule

module b_two_dimensions (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [1:0][1:0] x;
  logic [3:0] y;
  assign x = {v, 1'b0, v[0]};
  assign y = x;
  always_ff @(posedge ca) q <= ^{x[0], x[1][0]};
  always_ff @(posedge cb) p <= y[3];
endmodule

module b_byte (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  byte x;
  assign x = {v, 6'b0};
  always_ff @(posedge ca) q <= x[6];
  always_ff @(posedge cb) p <= x[7];
endmodule

module b_two_assignments (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [1:0] x;
  logic y;
  assign x = v, y = v[0] & v[1];
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_copy_in_a_module (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= e;
  logic [1:0] x;
  b_mirror #(2) u (.d(v), .q(x));
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_struct_input (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  b_pk::pair s;
  always_ff @(posedge ca) s.a <= d;
  always_ff @(posedge cb) s.b <= e;
  b_struct_in u (.ca(ca), .cb(cb), .x(s), .q(q), .p(p));
endmodule

module b_struct_output (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  b_pk::pair s;
  b_struct_out u (.ca(ca), .cb(cb), .d(d), .e(e), .x(s));
  always_ff @(posedge ca) q <= s.a;
  always_ff @(posedge cb) p <= s.b;
endmodule

module b_concat_comb (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  always_comb x = {b_q, a_q};
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[1];
endmodule

module b_copies_in_a_block (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic [1:0] x;
  logic [3:2] y;
  logic z;
  always_comb begin
    x = '0;
    x[0] = a_q;
    x[1] = b_q;
    {y[3], z} = ~x;
    y[2] = z;
  end
  always_ff @(posedge ca) q <= y[2];
  always_ff @(posedge cb) p <= y[3];
endmodule

module b_split #(parameter W = 2) (input logic ca, cb, input logic [W-1:0] x, output logic q, p);
  always_ff @(posedge ca) q <= x[0];
  always_ff @(posedge cb) p <= x[W-1];
endmodule

module b_made (input logic ca, cb, d, e, output logic [0:1] x);
  always_ff @(posedge ca) x[1] <= d;
  always_ff @(posedge cb) x[0] <= e;
endmodule

module b_wire (input logic [1:0] x, output logic [1:0] y);
  assign y = x;
endmodule

module b_concat_port (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  b_split u (.x({b_q, a_q}), .*);
endmodule

module b_concat_port_by_position (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  b_split #(3) u (ca, cb, ~{b_q, 1'b0, a_q}, q, p);
endmodule

module b_concat_output (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic y, z;
  b_made u (.x({y, z}), .*);
  always_ff @(posedge ca) q <= z;
  always_ff @(posedge cb) p <= y;
endmodule

module b_concat_through (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  logic y, z;
  b_wire u (.x({b_q, a_q}), .y({y, z}));
  always_ff @(posedge ca) q <= z;
  always_ff @(posedge cb) p <= y;
endmodule

module b_concat_port_in_a_loop (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [1:0] a, b, r, s;
  for (genvar g = 0; g < 2; g++) begin : l
    always_ff @(posedge ca) a[g] <= d;
    always_ff @(posedge cb) b[g] <= e;
    b_split u (.x({b[g], a[g]}), .q(r[g]), .p(s[g]), .*);
  end
  assign w = {r, s};
  assign q = 1'b0;
  assign p = 1'b0;
endmodule

module b_half_loops (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  always_ff @(posedge ca) q <= v[1];
  always_ff @(posedge cb) p <= v[2];
endmodule

module b_loop_readers (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  for (genvar g = 0; g < 4; g++) begin : r
    if (g > 1) always_ff @(posedge cb) w[g] <= v[g];
    else always_ff @(posedge ca) w[g] <= v[1-g];
  end
endmodule

module b_loop_logic (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [3:0] v;
  for (genvar g = 0; g < 2; g++) begin : la
    always_ff @(posedge ca) v[g] <= d;
  end
  for (genvar g = 2; g < 4; g++) begin : lb
    always_ff @(posedge cb) v[g] <= e;
  end
  logic [3:0] x, y;
  for (genvar g = 0; g < 4; g++) begin : r
    always_comb if (d) x[g] = v[g]; else x[g] = 1'b0;
    assign y[g] = i[0] ? x[g] : e;
  end
  always_ff @(posedge ca) q <= y[1];
  always_ff @(posedge cb) p <= y[2];
endmodule

// #798: bit 1 of `v` is a constant.
module constant_bit (input logic ca, cb, d, e, input logic [1:0] i, output logic q, p, output logic [3:0] w);
  logic [2:0] v;
  always_ff @(posedge cb) v[0] <= e;
  always_ff @(posedge ca) v[2] <= d;
  assign v[1] = 1'b0;
  always_ff @(posedge cb) p <= v[1];
endmodule
