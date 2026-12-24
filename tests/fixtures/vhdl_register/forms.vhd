-- Registers written as concurrent assignments (#519): `a_q` is launched by
-- clk_a and captured by clk_b in every entity, in
-- the form its name says.

library ieee; use ieee.std_logic_1164.all;
entity control is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture control_r of control is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  process (clk_b) begin
    if rising_edge(clk_b) then q <= a_q; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity capture is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture capture_r of capture is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity launch is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture launch_r of launch is
  signal a_q, s1, s2 : std_logic;
begin
  a_q <= d when rising_edge(clk_a);
  process (clk_b) begin
    if rising_edge(clk_b) then q <= a_q; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity both is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture both_r of both is
  signal a_q, s1, s2 : std_logic;
begin
  a_q <= d when rising_edge(clk_a);
  q <= a_q when falling_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity event is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture event_r of event is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when clk_b'event and clk_b = '1';
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity stable is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture stable_r of stable is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when '0' = clk_b and not clk_b'stable;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity selected_name is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture selected_name_r of selected_name is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when ieee.std_logic_1164.rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity negated is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture negated_r of negated is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= q when not rising_edge(clk_b) else a_q;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity async_reset is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture async_reset_r of async_reset is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= '0' when rst = '1' else a_q when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity enabled is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture enabled_r of enabled is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when rising_edge(clk_b) and en = '1' else unaffected;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity guarded_block is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture guarded_block_r of guarded_block is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  b : block (rising_edge(clk_b)) begin
    q <= guarded a_q;
  end block;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture sync_r of sync is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= a_q when rising_edge(clk_b);
  q <= s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_reset is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture sync_reset_r of sync_reset is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= '0' when rst = '1' else a_q when rising_edge(clk_b);
  q <= '0' when rst = '1' else s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity hold is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture hold_r of hold is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  q <= a_q when rising_edge(clk_b) and en = '1' else q;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_name is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture sync_name_r of sync_name is
  signal a_q, sync_q : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  sync_q <= a_q and en when rising_edge(clk_b);
  q <= sync_q when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity middle_used is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture middle_used_r of middle_used is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= a_q when rising_edge(clk_b);
  q <= s1 when rising_edge(clk_b);
  s2 <= s1 and en when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity as_enable is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture as_enable_r of as_enable is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= d when rising_edge(clk_b) and a_q = '1';
  q <= s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity async_load is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture async_load_r of async_load is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= a_q when en = '1' else '0' when rising_edge(clk_b);
  q <= s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity without_edge is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture without_edge_r of without_edge is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= a_q when rising_edge(clk_b) or en = '1';
  q <= s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity other_value is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture other_value_r of other_value is
  signal a_q, s1, s2 : std_logic;
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s1 <= a_q when rising_edge(clk_b) else d;
  q <= s1 when rising_edge(clk_b);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity shift is
  port (clk_a, clk_b, rst, en, d : in std_logic; q : out std_logic);
end entity;
architecture shift_r of shift is
  signal a_q : std_logic; signal s : std_logic_vector(1 downto 0);
begin
  process (clk_a) begin
    if rising_edge(clk_a) then a_q <= d; end if;
  end process;
  s <= s(0) & a_q when rising_edge(clk_b);
  q <= s(1);
end architecture;
