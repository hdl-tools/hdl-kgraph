-- Selects in port maps (#574). The tests edit the line `u : ...`: `q`, `rst` and
-- `m` are launched by ca.
library ieee; use ieee.std_logic_1164.all;
entity cap is
  port (c, d : in std_logic; q : out std_logic);
end entity;
architecture r of cap is begin
  process (c) begin
    if rising_edge(c) then q <= d; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity cap2 is
  port (c, d : in std_logic; q : out std_logic);
end entity;
architecture r of cap2 is begin
  process (c) begin
    if rising_edge(c) then q <= d; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync is
  port (c, d : in std_logic; q : out std_logic);
end entity;
architecture r of sync is
  signal m : std_logic;
begin
  m <= d when rising_edge(c);
  q <= m when rising_edge(c);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync2 is
  port (c : in std_logic; d : in std_logic_vector(1 downto 0);
        q : out std_logic_vector(1 downto 0));
end entity;
architecture r of sync2 is
  signal m : std_logic_vector(1 downto 0);
begin
  m <= d when rising_edge(c);
  q <= m when rising_edge(c);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity rcap is
  port (c, rst_n, d : in std_logic; q : out std_logic);
end entity;
architecture r of rcap is begin
  q <= '0' when rst_n = '0' else d when rising_edge(c);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity top is
  generic (G : integer := 1);
  port (ca, cb : in std_logic; clks : in std_logic_vector(1 downto 0);
        d : in std_logic_vector(3 downto 0); idx : in integer; r : out std_logic);
end entity;
architecture rt of top is
  constant K : integer := 2;
  type rows_t is array (0 to 3) of std_logic_vector(3 downto 0);
  signal q, o, v, rst : std_logic_vector(3 downto 0);
  signal m : rows_t;
  signal w : std_logic;
  signal w2 : std_logic_vector(1 downto 0);
  function f(x : integer) return std_logic is begin return '0'; end function;
begin
  process (ca) begin
    if rising_edge(ca) then
      q <= d;
      rst <= d;
      m(1) <= d;
    end if;
  end process;
  u : entity work.sync port map (c => cb, d => q(1), q => r);
end architecture;
